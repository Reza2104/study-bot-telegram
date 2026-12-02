"""Podcast script generation, two-voice TTS synthesis, and pure-Python MP3 merging (Phase 7)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.llm import GeminiStudyClient
from app.schemas import PodcastScript, StudyPackage
from app.tts import TTSProvider, TTSError, voice_for_speaker

logger = logging.getLogger(__name__)

# Keep a safe margin below Telegram's 50 MB upload ceiling (FR-24).
DEFAULT_MAX_AUDIO_PART_BYTES = 48 * 1024 * 1024
DEFAULT_PAUSE_MS = 350

# Standard ISO/IEC 13818-3 MPEG-2 Layer III silent frame:
# 24 kHz, 48 kbps, mono (matches edge-tts output format), 144 bytes = 24 ms per frame.
_MPEG2_L3_24KHZ_48KBPS_MONO_SILENCE_FRAME = b"\xff\xf3\x64\xc4" + (b"\x00" * 140)
_FRAME_DURATION_MS = 24


class PodcastError(Exception):
    """Raised when podcast generation fails."""


@dataclass(frozen=True)
class PodcastResult:
    """Artifacts generated for a podcast episode."""

    script: PodcastScript
    script_path: Path
    audio_paths: tuple[Path, ...]
    total_bytes: int
    estimated_minutes: float


def strip_id3_tags(mp3_bytes: bytes) -> bytes:
    """Remove leading ID3v2 header and trailing ID3v1 tag from an MP3 buffer."""
    data = mp3_bytes
    if len(data) >= 10 and data[:3] == b"ID3":
        # Synchsafe 28-bit integer size in bytes 6..9.
        size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        header_end = 10 + size
        if header_end < len(data):
            data = data[header_end:]

    if len(data) >= 128 and data[-128:-125] == b"TAG":
        data = data[:-128]

    return data


def make_silence_mp3(duration_ms: int = DEFAULT_PAUSE_MS) -> bytes:
    """Generate silent MPEG-2 Layer III frames (`24 kHz, 48 kbps, mono`) of `duration_ms`."""
    if duration_ms <= 0:
        return b""
    num_frames = max(1, round(duration_ms / _FRAME_DURATION_MS))
    return _MPEG2_L3_24KHZ_48KBPS_MONO_SILENCE_FRAME * num_frames


def merge_mp3_segments(
    segments: list[bytes],
    *,
    pause_ms: int = DEFAULT_PAUSE_MS,
) -> bytes:
    """Concatenate MP3 segments cleanly with short silent pauses between lines."""
    cleaned = [strip_id3_tags(seg) for seg in segments if seg]
    cleaned = [seg for seg in cleaned if seg]
    if not cleaned:
        raise PodcastError("Tidak ada segmen audio yang berhasil disintesis.")

    pause = make_silence_mp3(pause_ms)
    if not pause:
        return b"".join(cleaned)
    return pause.join(cleaned)


def split_mp3_segments_by_size(
    segments: list[bytes],
    *,
    max_bytes: int = DEFAULT_MAX_AUDIO_PART_BYTES,
    pause_ms: int = DEFAULT_PAUSE_MS,
) -> list[bytes]:
    """Merge segments into one MP3 or split cleanly at turn boundaries if > `max_bytes` (FR-24)."""
    cleaned = [strip_id3_tags(seg) for seg in segments if seg]
    cleaned = [seg for seg in cleaned if seg]
    if not cleaned:
        raise PodcastError("Tidak ada segmen audio yang berhasil disintesis.")

    pause = make_silence_mp3(pause_ms)
    parts: list[bytes] = []
    current_group: list[bytes] = []
    current_size = 0

    for seg in cleaned:
        extra = len(seg) + (len(pause) if current_group else 0)
        if current_group and (current_size + extra) > max_bytes:
            parts.append(pause.join(current_group) if pause else b"".join(current_group))
            current_group = [seg]
            current_size = len(seg)
        else:
            current_group.append(seg)
            current_size += extra

    if current_group:
        parts.append(pause.join(current_group) if pause else b"".join(current_group))

    return parts


def build_podcast_source_text(material_dir: Path) -> str:
    """Build clean source material text from `extracted.md` and/or `result.json`."""
    folder = Path(material_dir)
    extracted_path = folder / "extracted.md"
    result_path = folder / "result.json"

    sections: list[str] = []
    if result_path.exists():
        try:
            pkg = StudyPackage.model_validate_json(
                result_path.read_text(encoding="utf-8")
            )
            sections.append(f"# Judul Materi: {pkg.judul_materi}")
            sections.append(f"\n## Gambaran Umum\n{pkg.ringkasan.gambaran_umum}")
            for bagian in pkg.ringkasan.bagian:
                poin_str = "\n".join(f"- {p}" for p in bagian.poin_penting)
                sections.append(
                    f"\n## {bagian.judul}\n{poin_str}\n\n{bagian.penjelasan}"
                )
            if pkg.glosarium:
                glos_str = "\n".join(
                    f"- {g.istilah}: {g.arti}" for g in pkg.glosarium
                )
                sections.append(f"\n## Glosarium\n{glos_str}")
            sections.append(f"\n## Kesimpulan\n{pkg.ringkasan.kesimpulan}")
        except Exception:
            logger.debug("Gagal membaca result.json untuk podcast; fallback ke extracted.md.")

    if not sections and extracted_path.exists():
        sections.append(extracted_path.read_text(encoding="utf-8"))

    combined = "\n".join(sections).strip()
    if not combined:
        raise PodcastError(
            "File sumber materi (`result.json` / `extracted.md`) tidak ditemukan di folder lokal."
        )
    return combined


class PodcastGenerator:
    """End-to-end generator: material -> dialogue script -> two-voice MP3 files."""

    def __init__(
        self,
        *,
        llm_client: GeminiStudyClient,
        tts_provider: TTSProvider,
        max_part_bytes: int = DEFAULT_MAX_AUDIO_PART_BYTES,
        pause_ms: int = DEFAULT_PAUSE_MS,
    ) -> None:
        self.llm_client = llm_client
        self.tts_provider = tts_provider
        self.max_part_bytes = max_part_bytes
        self.pause_ms = pause_ms

    def generate(
        self,
        material_dir: Path,
        *,
        course_name: str = "Umum",
        target_minutes: int = 6,
        on_stage: Callable[[str], None] | None = None,
    ) -> PodcastResult:
        """Generate `podcast_script.md` and `podcast.mp3` (or multi-part MP3s) in `material_dir`."""
        folder = Path(material_dir)
        folder.mkdir(parents=True, exist_ok=True)

        source_text = build_podcast_source_text(folder)

        if on_stage is not None:
            on_stage("script")

        script = self.llm_client.generate_podcast_script(
            source_text,
            course_name=course_name,
            target_minutes=target_minutes,
        )

        script_path = folder / "podcast_script.md"
        script_path.write_text(
            script.to_markdown(course_name=course_name),
            encoding="utf-8",
        )

        if on_stage is not None:
            on_stage("tts")

        segments: list[bytes] = []
        for idx, line in enumerate(script.dialog, start=1):
            voice = voice_for_speaker(line.speaker)
            try:
                audio_bytes = self.tts_provider.synthesize(line.text, voice)
            except TTSError:
                logger.error("Gagal sintesis baris dialog ke-%d (speaker=%s).", idx, line.speaker)
                raise
            segments.append(audio_bytes)

        audio_parts = split_mp3_segments_by_size(
            segments,
            max_bytes=self.max_part_bytes,
            pause_ms=self.pause_ms,
        )

        audio_paths: list[Path] = []
        if len(audio_parts) == 1:
            mp3_path = folder / "podcast.mp3"
            mp3_path.write_bytes(audio_parts[0])
            audio_paths.append(mp3_path)
        else:
            for part_idx, part_bytes in enumerate(audio_parts, start=1):
                mp3_path = folder / f"podcast_part{part_idx}.mp3"
                mp3_path.write_bytes(part_bytes)
                audio_paths.append(mp3_path)

        total_bytes = sum(len(p) for p in audio_parts)
        estimated_minutes = round(script.total_words() / 135.0, 1)

        logger.info(
            "Podcast selesai: episode='%s', lines=%d, words=%d, parts=%d, bytes=%d",
            script.judul_episode,
            len(script.dialog),
            script.total_words(),
            len(audio_paths),
            total_bytes,
        )

        return PodcastResult(
            script=script,
            script_path=script_path,
            audio_paths=tuple(audio_paths),
            total_bytes=total_bytes,
            estimated_minutes=estimated_minutes,
        )
