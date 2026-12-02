"""Application entry point for Study Bot."""

from __future__ import annotations

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from app.auth import (
    DailyQuotaTracker,
    configure_admin_users,
    configure_allowed_users,
)
from app.config import ConfigError, Settings, load_settings
from app.handlers import (
    bantuan_command,
    batal_command,
    document_handler,
    error_handler,
    fallback_message_handler,
    format_callback_handler,
    gabung_command,
    id_command,
    kuota_command,
    merge_callback_handler,
    podcast_callback_handler,
    riwayat_command,
    start_command,
)
from app.llm import GeminiStudyClient
from app.pipeline import StudyPipeline
from app.podcast import PodcastGenerator
from app.storage import MaterialStorage
from app.tts import create_tts_provider

logger = logging.getLogger(__name__)


def setup_logging(logs_dir: Path) -> None:
    """Configure logging to both rotating file (`logs/bot.log`) and console."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "bot.log"

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    # Prevent httpx/httpcore from logging Telegram request URLs containing the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)


def build_application(settings: Settings) -> Application:
    """Create and configure the Telegram Bot Application."""
    configure_allowed_users(settings.allowed_user_ids)
    configure_admin_users(settings.admin_user_ids)
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    storage = MaterialStorage(
        settings.data_dir, per_user_dir=settings.per_user_storage
    )
    quota_tracker = DailyQuotaTracker(settings.data_dir / "_usage.json")
    llm_client = GeminiStudyClient.from_settings(settings)
    pipeline = StudyPipeline(
        storage=storage,
        llm_client=llm_client,
        max_quiz_polls=settings.max_quiz_polls,
        enable_vision=settings.enable_vision,
        max_vision_images=settings.max_vision_images,
    )
    tts_provider = create_tts_provider(settings.tts_provider)
    podcast_generator = PodcastGenerator(
        llm_client=llm_client,
        tts_provider=tts_provider,
    )

    application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .connect_timeout(20.0)
        .read_timeout(30.0)
        .write_timeout(60.0)
        .build()
    )
    application.bot_data["settings"] = settings
    application.bot_data["storage"] = storage
    application.bot_data["quota_tracker"] = quota_tracker
    application.bot_data["pipeline"] = pipeline
    application.bot_data["pending_jobs"] = {}
    application.bot_data["merge_sessions"] = {}
    application.bot_data["podcast_generator"] = podcast_generator
    application.bot_data["podcast_jobs"] = {}
    application.bot_data["podcast_lock"] = asyncio.Lock()

    application.add_handler(CommandHandler("id", id_command))
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("riwayat", riwayat_command))
    application.add_handler(CommandHandler("kuota", kuota_command))
    application.add_handler(CommandHandler("gabung", gabung_command))
    application.add_handler(CommandHandler("batal", batal_command))
    application.add_handler(CommandHandler(["bantuan", "help"], bantuan_command))
    application.add_handler(CallbackQueryHandler(merge_callback_handler, pattern=r"^merge:"))
    application.add_handler(CallbackQueryHandler(format_callback_handler, pattern=r"^fmt:"))
    application.add_handler(CallbackQueryHandler(podcast_callback_handler, pattern=r"^pod:"))
    application.add_handler(MessageHandler(filters.Document.ALL, document_handler))
    application.add_handler(
        MessageHandler(
            filters.ALL & ~filters.COMMAND & ~filters.Document.ALL,
            fallback_message_handler,
        )
    )
    application.add_error_handler(error_handler)

    return application


def main() -> None:
    """Load configuration, configure logging, and run long polling."""
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"[ERROR KONFIGURASI] {exc}", file=sys.stderr)
        sys.exit(1)

    setup_logging(settings.logs_dir)

    if not settings.allowed_user_ids:
        logger.warning(
            "ALLOWED_USER_IDS masih kosong! Semua perintah selain /id akan ditolak. "
            "Kirim /id ke bot dari akun Telegram kamu, lalu masukkan ID tersebut ke .env "
            "dan restart bot."
        )

    logger.info(
        "Memulai Study Bot (model=%s, allowed_users=%d, data_dir=%s)",
        settings.gemini_model,
        len(settings.allowed_user_ids),
        settings.data_dir,
    )

    application = build_application(settings)
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        bootstrap_retries=5,
    )


if __name__ == "__main__":
    main()
