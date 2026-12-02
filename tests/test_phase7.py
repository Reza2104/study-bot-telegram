"""Unit tests for Phase 7 (offline): podcast schema, TTS interface, MP3 merging/splitting, and callback."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app import auth
from app.config import ConfigError, load_settings
from app.delivery import deliver_podcast
from app.handlers import PodcastJob, podcast_callback_handler
from app.llm import GeminiStudyClient, LLMQuotaError
from app.podcast import (
    PodcastGenerator,
    make_silence_mp3,
    merge_mp3_segments,
    split_mp3_segments_by_size,
    strip_id3_tags,
)
from app.schemas import PodcastScript
from app.tts import (
    VOICE_SPEAKER_A,
    VOICE_SPEAKER_B,
    EdgeTTSProvider,
    FallbackTTSProvider,
    GTTSProvider,
    TTSError,
    create_tts_provider,
    voice_for_speaker,
)


def _sample_podcast_script_dict() -> dict:
    return {
        "judul_episode": "Ngobrol Santai Logistik Farmasi Saat Bencana",
        "dialog": [
            {"speaker": "A", "text": "Halo teman-teman, kali ini kita bahas logistik farmasi saat bencana."},
            {"speaker": "B", "text": "Betul banget, materinya mulai dari kesiapsiagaan sampai rehabilitasi."},
            {"speaker": "A", "text": "Bedanya metode FEFO dan FIFO di gudang darurat apa sih?"},
            {"speaker": "B", "text": "FEFO mengeluarkan obat berdasarkan tanggal kedaluwarsa paling dekat dulu."},
            {"speaker": "A", "text": "Oh gitu, terus kalau obat donasi dari luar negeri ada syarat khususnya?"},
            {"speaker": "B", "text": "Ada dong, kedaluwarsa minimal dua tahun dan berat karton maksimal lima puluh kilogram."},
        ],
    }


class _FakeTTS:
    """Deterministic in-memory TTS provider implementing `synthesize(text, voice) -> bytes`."""

    def __init__(self, frame_repeats: int = 2) -> None:
        self.calls: list[tuple[str, str]] = []
        self.frame_repeats = frame_repeats

    def synthesize(self, text: str, voice: str) -> bytes:
        self.calls.append((text, voice))
        # Valid-looking MP3 payload wrapped with fake ID3v2 + ID3v1 tags to verify stripping.
        id3_header = b"ID3\x03\x00\x00\x00\x00\x00\x05hello"
        mp3_body = (b"\xff\xf3\x64\xc4" + (b"\x11" * 140)) * self.frame_repeats
        id3v1_tail = b"TAG" + (b"\x00" * 125)
        return id3_header + mp3_body + id3v1_tail


class TestPodcastSchemas:
    def test_valid_podcast_script_passes_and_formats_markdown(self) -> None:
        script = PodcastScript.model_validate(_sample_podcast_script_dict())
        assert len(script.dialog) == 6
        assert script.to_dialogue_dicts()[0]["speaker"] == "A"
        md = script.to_markdown(course_name="Farmasi Bencana")
        assert "Ardi (Host A)" in md
        assert "Gadis (Host B)" in md
        assert "Farmasi Bencana" in md

    def test_podcast_script_too_short_fails(self) -> None:
        data = _sample_podcast_script_dict()
        data["dialog"] = data["dialog"][:3]
        with pytest.raises(ValidationError, match="minimal 6 baris"):
            PodcastScript.model_validate(data)

    def test_podcast_script_single_speaker_only_fails(self) -> None:
        data = _sample_podcast_script_dict()
        for line in data["dialog"]:
            line["speaker"] = "A"
        with pytest.raises(ValidationError, match="kedua pembicara"):
            PodcastScript.model_validate(data)


class TestTTSModule:
    def test_voice_mapping_and_factory(self) -> None:
        assert voice_for_speaker("A") == VOICE_SPEAKER_A == "id-ID-ArdiNeural"
        assert voice_for_speaker("B") == VOICE_SPEAKER_B == "id-ID-GadisNeural"
        with pytest.raises(TTSError):
            voice_for_speaker("C")

        assert isinstance(create_tts_provider("edge"), EdgeTTSProvider)
        assert isinstance(create_tts_provider("gtts"), GTTSProvider)
        with pytest.raises(TTSError):
            create_tts_provider("unknown")

    def test_fallback_tts_switches_when_primary_fails(self) -> None:
        class BrokenTTS:
            def synthesize(self, text: str, voice: str) -> bytes:
                raise TTSError("edge down")

        backup = _FakeTTS()
        provider = FallbackTTSProvider(primary=BrokenTTS(), fallback=backup)
        audio = provider.synthesize("Halo", VOICE_SPEAKER_A)
        assert len(audio) > 0
        assert len(backup.calls) == 1

    def test_edge_tts_missing_package_raises_clear_error(self) -> None:
        provider = EdgeTTSProvider(retries=0)
        # In offline Phase 7 before pip install edge-tts, it should raise a clear TTSError.
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            with pytest.raises(TTSError, match="pip install edge-tts"):
                provider.synthesize("Halo dunia", VOICE_SPEAKER_A)

    def test_config_validates_tts_provider(self) -> None:
        base = {
            "TELEGRAM_BOT_TOKEN": "tok",
            "GEMINI_API_KEY": "key",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
        }
        assert load_settings(base).tts_provider == "edge"
        assert load_settings({**base, "TTS_PROVIDER": "gtts"}).tts_provider == "gtts"
        with pytest.raises(ConfigError, match="TTS_PROVIDER"):
            load_settings({**base, "TTS_PROVIDER": "invalid_tts"})


class TestPodcastMP3AndGenerator:
    def test_strip_id3_and_silence_frames(self) -> None:
        raw = b"ID3\x03\x00\x00\x00\x00\x00\x04ABCD" + b"\xff\xf3\x64\xc4DATA" + (b"TAG" + b"\x00" * 125)
        assert strip_id3_tags(raw) == b"\xff\xf3\x64\xc4DATA"

        silence = make_silence_mp3(240)  # 10 frames * 144 bytes
        assert len(silence) == 10 * 144
        assert silence.startswith(b"\xff\xf3\x64\xc4")

    def test_merge_and_split_mp3_segments(self) -> None:
        seg = b"\xff\xf3\x64\xc4" + (b"\x22" * 140)
        merged = merge_mp3_segments([seg, seg], pause_ms=48)  # 2 frames silence = 288 bytes
        assert len(merged) == 144 + 288 + 144

        # Force splitting across 2 parts when max_bytes is small.
        parts = split_mp3_segments_by_size([seg, seg, seg, seg], max_bytes=450, pause_ms=48)
        assert len(parts) >= 2
        assert all(len(p) <= 450 for p in parts)

    def test_podcast_generator_creates_script_and_mp3_with_alternating_voices(
        self, tmp_path: Path
    ) -> None:
        material_dir = tmp_path / "Farmasi" / "20261202-1100_Bencana"
        material_dir.mkdir(parents=True)
        (material_dir / "extracted.md").write_text(
            "# Ekstraksi\n## Slide 1\nPengelolaan obat bencana menggunakan FEFO dan FIFO.",
            encoding="utf-8",
        )

        script_json = json.dumps(_sample_podcast_script_dict(), ensure_ascii=False)
        llm_client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.5-flash-lite",
            raw_generator=lambda _p, _s: script_json,
        )
        fake_tts = _FakeTTS(frame_repeats=2)
        stages: list[str] = []

        generator = PodcastGenerator(
            llm_client=llm_client,
            tts_provider=fake_tts,
            pause_ms=48,
        )
        result = generator.generate(
            material_dir,
            course_name="Farmasi Bencana",
            target_minutes=6,
            on_stage=stages.append,
        )

        assert stages == ["script", "tts"]
        assert result.script_path == material_dir / "podcast_script.md"
        assert result.script_path.exists()
        assert len(result.audio_paths) == 1
        assert result.audio_paths[0] == material_dir / "podcast.mp3"
        assert result.audio_paths[0].exists()
        assert result.audio_paths[0].read_bytes().startswith(b"\xff\xf3\x64\xc4")

        # Verify speakers alternate A -> B -> A -> B -> A -> B
        voices_used = [voice for _text, voice in fake_tts.calls]
        assert voices_used == [
            VOICE_SPEAKER_A,
            VOICE_SPEAKER_B,
            VOICE_SPEAKER_A,
            VOICE_SPEAKER_B,
            VOICE_SPEAKER_A,
            VOICE_SPEAKER_B,
        ]

    def test_podcast_generator_splits_large_audio_into_parts(
        self, tmp_path: Path
    ) -> None:
        material_dir = tmp_path / "mat"
        material_dir.mkdir()
        (material_dir / "extracted.md").write_text("## Slide 1\nIsi materi.", encoding="utf-8")

        script_json = json.dumps(_sample_podcast_script_dict(), ensure_ascii=False)
        generator = PodcastGenerator(
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=lambda _p, _s: script_json,
            ),
            tts_provider=_FakeTTS(frame_repeats=2),
            max_part_bytes=700,
            pause_ms=48,
        )
        result = generator.generate(material_dir, course_name="Umum")

        assert len(result.audio_paths) >= 2
        assert result.audio_paths[0].name == "podcast_part1.mp3"
        assert result.audio_paths[1].name == "podcast_part2.mp3"
        assert all(p.exists() for p in result.audio_paths)


class TestPodcastDeliveryAndCallback:
    def test_deliver_podcast_sends_audio_parts_and_script(self, tmp_path: Path) -> None:
        p1 = tmp_path / "podcast_part1.mp3"
        p2 = tmp_path / "podcast_part2.mp3"
        sp = tmp_path / "podcast_script.md"
        p1.write_bytes(b"\xff\xf3\x64\xc4" + b"\x00" * 140)
        p2.write_bytes(b"\xff\xf3\x64\xc4" + b"\x00" * 140)
        sp.write_text("# Skrip", encoding="utf-8")

        bot = SimpleNamespace(send_audio=AsyncMock(), send_document=AsyncMock())
        sent = asyncio.run(
            deliver_podcast(
                bot=bot,
                chat_id=123,
                title="Episode Uji",
                performer="Study Bot",
                audio_paths=[p1, p2],
                script_path=sp,
            )
        )

        assert sent == 2
        assert bot.send_audio.await_count == 2
        assert "Bagian 1/2" in bot.send_audio.await_args_list[0].kwargs["title"]
        assert "Bagian 2/2" in bot.send_audio.await_args_list[1].kwargs["title"]
        bot.send_document.assert_awaited_once()

    def test_podcast_callback_handler_end_to_end_and_error_handling(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        material_dir = tmp_path / "Farmasi" / "20261202-1115_Bencana"
        material_dir.mkdir(parents=True)
        (material_dir / "extracted.md").write_text("## Slide 1\nMateri farmasi.", encoding="utf-8")

        script_json = json.dumps(_sample_podcast_script_dict(), ensure_ascii=False)
        generator = PodcastGenerator(
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=lambda _p, _s: script_json,
            ),
            tts_provider=_FakeTTS(),
            pause_ms=48,
        )

        status_edit_mock = AsyncMock()
        status_msg = SimpleNamespace(edit_text=status_edit_mock)
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=status_msg),
            send_audio=AsyncMock(),
            send_document=AsyncMock(),
        )

        job = PodcastJob(
            podcast_id="pod1234567",
            user_id=111111,
            chat_id=111111,
            material_dir=material_dir,
            course_name="Farmasi Bencana",
            title="Logistik Bencana",
            created_at=datetime.now(),
        )
        ctx = SimpleNamespace(
            bot=bot,
            bot_data={
                "podcast_generator": generator,
                "podcast_jobs": {job.podcast_id: job},
                "podcast_lock": asyncio.Lock(),
            },
        )
        query = SimpleNamespace(
            data="pod:pod1234567",
            answer=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=query,
        )

        asyncio.run(podcast_callback_handler(update, ctx))

        assert job.podcast_id not in ctx.bot_data["podcast_jobs"]
        bot.send_audio.assert_awaited_once()
        bot.send_document.assert_awaited_once()
        assert "Podcast selesai" in status_edit_mock.await_args_list[-1].args[0]

    def test_podcast_callback_handles_missing_edge_tts_or_quota_gracefully(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        material_dir = tmp_path / "mat"
        material_dir.mkdir()
        (material_dir / "extracted.md").write_text("## Slide 1\nMateri.", encoding="utf-8")

        def raise_quota(_p: str, _s: type) -> str:
            raise LLMQuotaError("Kuota gratis Gemini habis.")

        generator = PodcastGenerator(
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=raise_quota,
            ),
            tts_provider=_FakeTTS(),
        )

        status_edit_mock = AsyncMock()
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(edit_text=status_edit_mock)),
            send_audio=AsyncMock(),
            send_document=AsyncMock(),
        )
        job = PodcastJob(
            podcast_id="poderr1234",
            user_id=111111,
            chat_id=111111,
            material_dir=material_dir,
            course_name="Umum",
            title="Uji",
            created_at=datetime.now(),
        )
        ctx = SimpleNamespace(
            bot=bot,
            bot_data={
                "podcast_generator": generator,
                "podcast_jobs": {job.podcast_id: job},
                "podcast_lock": asyncio.Lock(),
            },
        )
        query = SimpleNamespace(
            data="pod:poderr1234",
            answer=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=query,
        )

        asyncio.run(podcast_callback_handler(update, ctx))
        assert "Kuota gratis Gemini habis" in status_edit_mock.await_args_list[-1].args[0]
