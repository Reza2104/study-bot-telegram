"""Configuration loader and validator for Study Bot."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


VALID_TTS_PROVIDERS: frozenset[str] = frozenset({"edge", "gtts"})


@dataclass(frozen=True)
class Settings:
    """Validated application settings loaded from environment variables."""

    telegram_bot_token: str = field(repr=False)
    allowed_user_ids: frozenset[int]
    gemini_api_key: str = field(repr=False)
    gemini_model: str
    data_dir: Path
    logs_dir: Path
    max_quiz_polls: int
    podcast_target_minutes: int
    tts_provider: str = "edge"
    enable_vision: bool = True
    max_vision_images: int = 8
    admin_user_ids: frozenset[int] = frozenset()
    daily_limit_per_user: int = 0
    per_user_storage: bool = False


def _parse_allowed_user_ids(raw: str) -> frozenset[int]:
    """Parse comma-separated Telegram user IDs into a frozenset of integers."""
    cleaned = raw.strip()
    if not cleaned:
        return frozenset()

    ids: set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            user_id = int(token)
        except ValueError as exc:
            raise ConfigError(
                f"ALLOWED_USER_IDS mengandung nilai tidak valid: '{token}'. "
                "Gunakan angka ID Telegram, pisahkan dengan koma jika lebih dari satu."
            ) from exc
        if user_id <= 0:
            raise ConfigError(
                f"ALLOWED_USER_IDS harus berupa bilangan bulat positif, bukan '{token}'."
            )
        ids.add(user_id)

    return frozenset(ids)


def _parse_positive_int(raw: str | None, *, name: str, default: int) -> int:
    """Parse a positive integer environment variable with a default."""
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(
            f"Variabel {name} harus berupa angka bulat, ditemukan: '{raw}'."
        ) from exc
    if value <= 0:
        raise ConfigError(f"Variabel {name} harus lebih besar dari 0.")
    return value


def _parse_non_negative_int(raw: str | None, *, name: str, default: int) -> int:
    """Parse a non-negative integer environment variable (0 allowed)."""
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ConfigError(
            f"Variabel {name} harus berupa angka bulat, ditemukan: '{raw}'."
        ) from exc
    if value < 0:
        raise ConfigError(f"Variabel {name} tidak boleh negatif.")
    return value


def _parse_bool(raw: str | None, *, name: str, default: bool) -> bool:
    """Parse a boolean environment variable (`true`/`false`/`1`/`0`)."""
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "ya", "on"}:
        return True
    if cleaned in {"0", "false", "no", "tidak", "off"}:
        return False
    raise ConfigError(
        f"Variabel {name} harus berupa true/false, ditemukan: '{raw}'."
    )


def _resolve_path(raw: str | None, *, default_relative: str) -> Path:
    """Resolve a path relative to BASE_DIR when not absolute."""
    value = (raw or "").strip() or default_relative
    path = Path(value)
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()
    return path


def load_settings(
    env: Mapping[str, str] | None = None,
    *,
    env_path: Path | None = None,
) -> Settings:
    """Load and validate settings from `.env` and environment variables.

    Args:
        env: Optional mapping to read values from (primarily for tests).
             When omitted, loads `.env` and reads from `os.environ`.
        env_path: Optional explicit path to a `.env` file.
    """
    if env is None:
        dotenv_file = env_path if env_path is not None else BASE_DIR / ".env"
        if dotenv_file.exists():
            load_dotenv(dotenv_path=dotenv_file, override=False)
        source: Mapping[str, str] = os.environ
    else:
        source = env

    missing: list[str] = []
    telegram_bot_token = (source.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not telegram_bot_token:
        missing.append("TELEGRAM_BOT_TOKEN")

    gemini_api_key = (source.get("GEMINI_API_KEY") or "").strip()
    if not gemini_api_key:
        missing.append("GEMINI_API_KEY")

    gemini_model = (source.get("GEMINI_MODEL") or "").strip()
    if not gemini_model:
        missing.append("GEMINI_MODEL")

    if missing:
        missing_str = ", ".join(missing)
        raise ConfigError(
            f"Konfigurasi wajib di .env belum diisi: {missing_str}. "
            "Salin .env.example menjadi .env lalu lengkapi nilainya."
        )

    allowed_user_ids = _parse_allowed_user_ids(source.get("ALLOWED_USER_IDS") or "")
    data_dir = _resolve_path(source.get("DATA_DIR"), default_relative="data")
    logs_dir = _resolve_path(source.get("LOGS_DIR"), default_relative="logs")
    max_quiz_polls = _parse_positive_int(
        source.get("MAX_QUIZ_POLLS"), name="MAX_QUIZ_POLLS", default=10
    )
    podcast_target_minutes = _parse_positive_int(
        source.get("PODCAST_TARGET_MINUTES"),
        name="PODCAST_TARGET_MINUTES",
        default=6,
    )
    tts_provider = (source.get("TTS_PROVIDER") or "edge").strip().lower()
    if tts_provider not in VALID_TTS_PROVIDERS:
        allowed_str = ", ".join(sorted(VALID_TTS_PROVIDERS))
        raise ConfigError(
            f"Variabel TTS_PROVIDER tidak valid: '{tts_provider}'. Pilihan yang didukung: {allowed_str}."
        )
    enable_vision = _parse_bool(
        source.get("ENABLE_VISION"), name="ENABLE_VISION", default=True
    )
    max_vision_images = _parse_positive_int(
        source.get("MAX_VISION_IMAGES"), name="MAX_VISION_IMAGES", default=8
    )
    admin_user_ids = _parse_allowed_user_ids(source.get("ADMIN_USER_IDS") or "")
    daily_limit_per_user = _parse_non_negative_int(
        source.get("DAILY_LIMIT_PER_USER"), name="DAILY_LIMIT_PER_USER", default=0
    )
    per_user_storage = _parse_bool(
        source.get("PER_USER_STORAGE"), name="PER_USER_STORAGE", default=False
    )

    return Settings(
        telegram_bot_token=telegram_bot_token,
        allowed_user_ids=allowed_user_ids,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        data_dir=data_dir,
        logs_dir=logs_dir,
        max_quiz_polls=max_quiz_polls,
        podcast_target_minutes=podcast_target_minutes,
        tts_provider=tts_provider,
        enable_vision=enable_vision,
        max_vision_images=max_vision_images,
        admin_user_ids=admin_user_ids,
        daily_limit_per_user=daily_limit_per_user,
        per_user_storage=per_user_storage,
    )
