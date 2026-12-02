"""Pluggable Text-to-Speech (TTS) abstraction for Phase 7 podcasts (FR-23, FR-25).

Primary implementation uses `edge-tts` (id-ID-ArdiNeural & id-ID-GadisNeural)
with lazy imports so the rest of the bot works even before `edge-tts` is installed,
plus an optional `gTTS` fallback provider.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from collections.abc import Callable
from typing import Protocol, runtime_checkable

logger = logging.getLogger(__name__)

VOICE_SPEAKER_A = "id-ID-ArdiNeural"
VOICE_SPEAKER_B = "id-ID-GadisNeural"


class TTSError(Exception):
    """Raised when text-to-speech synthesis fails."""


@runtime_checkable
class TTSProvider(Protocol):
    """Minimal swappable TTS interface required by FR-25."""

    def synthesize(self, text: str, voice: str) -> bytes:
        """Synthesize `text` using `voice` and return MP3 audio bytes."""
        ...


class EdgeTTSProvider:
    """TTS provider backed by `edge-tts` (free Microsoft Edge neural voices)."""

    def __init__(
        self,
        *,
        retries: int = 2,
        retry_delay_seconds: float = 1.5,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.retries = retries
        self.retry_delay_seconds = retry_delay_seconds
        self._sleep = sleep_fn

    async def _synthesize_async(self, edge_tts_mod, text: str, voice: str) -> bytes:
        communicate = edge_tts_mod.Communicate(text=text, voice=voice)
        chunks: list[bytes] = []
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                chunks.append(chunk["data"])
        audio = b"".join(chunks)
        if not audio:
            raise TTSError("edge-tts mengembalikan audio kosong.")
        return audio

    def synthesize(self, text: str, voice: str) -> bytes:
        cleaned = (text or "").strip()
        if not cleaned:
            raise TTSError("Teks untuk sintesis suara tidak boleh kosong.")

        try:
            import edge_tts  # type: ignore[import-not-found]
        except ImportError as exc:
            raise TTSError(
                "Library 'edge-tts' belum terpasang di venv. "
                "Pasang dulu dengan: pip install edge-tts"
            ) from exc

        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                return asyncio.run(self._synthesize_async(edge_tts, cleaned, voice))
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Sintesis edge-tts gagal (attempt %d/%d, voice=%s): %s",
                    attempt + 1,
                    self.retries + 1,
                    voice,
                    exc,
                )
                if attempt < self.retries:
                    self._sleep(self.retry_delay_seconds * (attempt + 1))

        raise TTSError(
            f"Gagal membuat audio lewat edge-tts setelah {self.retries + 1} percobaan: {last_exc}"
        ) from last_exc


class GTTSProvider:
    """Fallback free TTS provider backed by `gTTS` (Google Translate TTS)."""

    def synthesize(self, text: str, voice: str) -> bytes:
        cleaned = (text or "").strip()
        if not cleaned:
            raise TTSError("Teks untuk sintesis suara tidak boleh kosong.")

        try:
            from gtts import gTTS  # type: ignore[import-not-found]
        except ImportError as exc:
            raise TTSError(
                "Library fallback 'gTTS' belum terpasang. "
                "Pasang dulu dengan: pip install gTTS"
            ) from exc

        try:
            buf = io.BytesIO()
            # gTTS Indonesian does not offer distinct male/female voices; still serves as emergency fallback.
            tts = gTTS(text=cleaned, lang="id", slow=False)
            tts.write_to_fp(buf)
            audio = buf.getvalue()
        except Exception as exc:
            raise TTSError(f"Gagal membuat audio lewat gTTS: {exc}") from exc

        if not audio:
            raise TTSError("gTTS mengembalikan audio kosong.")
        return audio


class FallbackTTSProvider:
    """Tries `primary` TTS provider first and falls back to `fallback` on `TTSError`."""

    def __init__(self, primary: TTSProvider, fallback: TTSProvider | None = None) -> None:
        self.primary = primary
        self.fallback = fallback

    def synthesize(self, text: str, voice: str) -> bytes:
        try:
            return self.primary.synthesize(text, voice)
        except TTSError as primary_exc:
            if self.fallback is None:
                raise
            logger.warning(
                "TTS utama gagal (%s); mencoba fallback TTS...",
                primary_exc,
            )
            return self.fallback.synthesize(text, voice)


def voice_for_speaker(speaker: str) -> str:
    """Map dialogue speaker code ('A' or 'B') to neural voice name."""
    if speaker == "A":
        return VOICE_SPEAKER_A
    if speaker == "B":
        return VOICE_SPEAKER_B
    raise TTSError(f"Kode speaker tidak dikenal: '{speaker}'.")


def create_tts_provider(provider_name: str = "edge") -> TTSProvider:
    """Instantiate the configured TTS provider (`edge` or `gtts`)."""
    normalized = (provider_name or "edge").strip().lower()
    if normalized == "edge":
        return EdgeTTSProvider()
    if normalized == "gtts":
        return GTTSProvider()
    raise TTSError(
        f"Provider TTS '{provider_name}' tidak didukung. Pilih 'edge' atau 'gtts'."
    )
