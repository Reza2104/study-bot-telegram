"""Telegram delivery module for documents and quiz polls (FR-16)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from telegram import Bot, Poll
from telegram.error import TelegramError

from app.schemas import QuizItem, StudyPackage

logger = logging.getLogger(__name__)

# Official Telegram Bot API limits (verified against core.telegram.org).
TELEGRAM_POLL_QUESTION_MAX = 300
TELEGRAM_POLL_OPTION_MAX = 100
TELEGRAM_POLL_EXPLANATION_MAX = 200
TELEGRAM_UPLOAD_MAX_BYTES = 50 * 1024 * 1024

_WHITESPACE_RE = re.compile(r"\s+")
_OPTION_LABEL_PREFIX_RE = re.compile(r"^[A-Ea-e][.)]\s+")
OPTION_LABELS = ("A", "B", "C", "D", "E")


@dataclass(frozen=True)
class PreparedQuizPoll:
    """Quiz poll fields sanitized and truncated to Telegram Bot API limits."""

    question: str
    options: tuple[str, ...]
    correct_option_id: int
    explanation: str


@dataclass(frozen=True)
class DeliveryReport:
    """Summary of what was successfully sent to Telegram."""

    documents_sent: int
    polls_sent: int
    poll_errors: int


def truncate_clean(text: str, max_length: int) -> str:
    """Collapse whitespace and cleanly truncate text with an ellipsis if needed."""
    cleaned = _WHITESPACE_RE.sub(" ", (text or "").strip())
    if len(cleaned) <= max_length:
        return cleaned
    if max_length <= 1:
        return cleaned[:max_length]

    budget = max_length - 1
    cut = cleaned[:budget]
    last_space = cut.rfind(" ")
    if last_space >= int(budget * 0.6):
        cut = cut[:last_space]
    return cut.rstrip(" ,;:-") + "…"


def _format_option_with_label(text: str, index: int) -> str:
    """Ensure option starts with a clean `A. `..`E. ` label within Telegram's 100-char limit."""
    stripped = _OPTION_LABEL_PREFIX_RE.sub("", _WHITESPACE_RE.sub(" ", (text or "").strip()))
    label = OPTION_LABELS[index] if index < len(OPTION_LABELS) else str(index + 1)
    prefix = f"{label}. "
    body = truncate_clean(stripped, TELEGRAM_POLL_OPTION_MAX - len(prefix))
    return f"{prefix}{body}"


def prepare_quiz_poll(item: QuizItem) -> PreparedQuizPoll:
    """Prepare a `QuizItem` so question, options (A-E), and explanation obey Telegram limits."""
    question = truncate_clean(item.pertanyaan, TELEGRAM_POLL_QUESTION_MAX)
    explanation = truncate_clean(item.penjelasan, TELEGRAM_POLL_EXPLANATION_MAX)

    raw_options = [
        _format_option_with_label(opt, idx) for idx, opt in enumerate(item.opsi)
    ]

    # Ensure truncated options remain unique even if two long options shared a prefix.
    seen: dict[str, int] = {}
    unique_options: list[str] = []
    for idx, opt in enumerate(raw_options):
        key = opt.casefold()
        if key not in seen:
            seen[key] = 1
            unique_options.append(opt)
        else:
            seen[key] += 1
            tag = f" ({idx + 1})"
            trimmed = truncate_clean(opt, TELEGRAM_POLL_OPTION_MAX - len(tag))
            unique_options.append(f"{trimmed}{tag}")

    return PreparedQuizPoll(
        question=question,
        options=tuple(unique_options),
        correct_option_id=item.index_benar,
        explanation=explanation,
    )


async def deliver_study_package(
    *,
    bot: Bot,
    chat_id: int,
    package: StudyPackage,
    documents: list[tuple[Path, str]],
    max_quiz_polls: int = 10,
    poll_delay_seconds: float = 1.0,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> DeliveryReport:
    """Send generated study documents followed by Telegram quiz polls."""
    documents_sent = 0
    for file_path, caption in documents:
        path = Path(file_path)
        if not path.exists():
            logger.warning("Dokumen tidak ditemukan saat pengiriman: %s", path)
            continue

        file_size = path.stat().st_size
        if file_size > TELEGRAM_UPLOAD_MAX_BYTES:
            logger.error(
                "Ukuran file '%s' (%d bytes) melebihi batas unggah Telegram 50 MB.",
                path.name,
                file_size,
            )
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    f"File {path.name} terlalu besar (> 50 MB) untuk dikirim lewat Telegram, "
                    "namun sudah tersimpan di folder lokal laptop."
                ),
            )
            continue

        with path.open("rb") as file_handle:
            await bot.send_document(
                chat_id=chat_id,
                document=file_handle,
                filename=path.name,
                caption=caption,
            )
        documents_sent += 1

    quiz_items = package.quiz[: max(0, max_quiz_polls)]
    polls_sent = 0
    poll_errors = 0

    for idx, item in enumerate(quiz_items):
        prepared = prepare_quiz_poll(item)
        try:
            await bot.send_poll(
                chat_id=chat_id,
                question=prepared.question,
                options=list(prepared.options),
                type=Poll.QUIZ,
                correct_option_id=prepared.correct_option_id,
                explanation=prepared.explanation,
                is_anonymous=True,
            )
            polls_sent += 1
        except TelegramError:
            poll_errors += 1
            logger.exception(
                "Gagal mengirim quiz poll ke-%d untuk materi '%s'.",
                idx + 1,
                package.judul_materi,
            )

        if idx < len(quiz_items) - 1 and poll_delay_seconds > 0:
            await sleep_fn(poll_delay_seconds)

    return DeliveryReport(
        documents_sent=documents_sent,
        polls_sent=polls_sent,
        poll_errors=poll_errors,
    )


async def deliver_podcast(
    *,
    bot: Bot,
    chat_id: int,
    title: str,
    performer: str,
    audio_paths: list[Path] | tuple[Path, ...],
    script_path: Path | None = None,
) -> int:
    """Send generated podcast MP3 part(s) via `send_audio` and the dialogue script (FR-24)."""
    sent_audio = 0
    total_parts = len(audio_paths)

    for idx, raw_path in enumerate(audio_paths, start=1):
        path = Path(raw_path)
        if not path.exists():
            logger.warning("File audio podcast tidak ditemukan: %s", path)
            continue

        part_title = (
            f"{title} (Bagian {idx}/{total_parts})" if total_parts > 1 else title
        )
        caption = (
            f"Podcast Belajar ({idx}/{total_parts}) — {title}"
            if total_parts > 1
            else f"Podcast Belajar — {title}"
        )

        with path.open("rb") as audio_handle:
            await bot.send_audio(
                chat_id=chat_id,
                audio=audio_handle,
                filename=path.name,
                title=part_title,
                performer=performer,
                caption=caption,
            )
        sent_audio += 1

    if script_path is not None and Path(script_path).exists():
        sp = Path(script_path)
        with sp.open("rb") as doc_handle:
            await bot.send_document(
                chat_id=chat_id,
                document=doc_handle,
                filename=sp.name,
                caption=f"Skrip Dialog Podcast — {title}",
            )

    return sent_audio
