"""Telegram bot command, document upload, history, and inline-button handlers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import html
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import NetworkError, TelegramError, TimedOut
from telegram.ext import ContextTypes

from app.auth import (
    UNAUTHORIZED_MESSAGE,
    DailyQuotaTracker,
    QuotaStatus,
    format_quota_exceeded_message,
    format_quota_status_message,
    is_admin,
    is_allowed,
)
from app.config import BASE_DIR
from app.delivery import deliver_podcast
from app.llm import LLMError, LLMQuotaError
from app.pipeline import (
    PendingFile,
    PendingJob,
    PipelineBusyError,
    StudyPipeline,
    format_completion_message,
)
from app.podcast import PodcastError, PodcastGenerator
from app.pptx_extract import PPTXExtractionError
from app.render_pdf import PDFRenderError
from app.storage import MaterialStorage, OutputFormat
from app.tts import TTSError

logger = logging.getLogger(__name__)

# Official Telegram Bot API getFile download limit (20 MB).
MAX_TELEGRAM_DOWNLOAD_BYTES = 20 * 1024 * 1024

VALID_FORMATS: frozenset[str] = frozenset({"html", "pdf", "both"})
PENDING_JOB_TTL_MINUTES = 30
PODCAST_JOB_TTL_HOURS = 24
MAX_MERGE_FILES = 5


@dataclass
class MergeSession:
    """In-progress multi-PPTX collection session started via `/gabung` (Phase 8.2)."""

    user_id: int
    chat_id: int
    course_name: str
    files: list[PendingFile]
    created_at: datetime


@dataclass(frozen=True)
class PodcastJob:
    """Metadata stored for the `[Buat Podcast]` button after a study package completes."""

    podcast_id: str
    user_id: int
    chat_id: int
    material_dir: Path
    course_name: str
    title: str
    created_at: datetime

START_MESSAGE = (
    "Halo! Selamat datang di *Study Bot*.\n\n"
    "Bot ini membantumu mengubah file PowerPoint (`.pptx`) dari dosen menjadi paket belajar:\n"
    "• Ringkasan materi (format HTML / PDF / keduanya)\n"
    "• Flashcard HTML interaktif\n"
    "• Quiz poll Telegram (studi kasus A–E)\n\n"
    "Cara pakai:\n"
    "1. Kirim file `.pptx` ke chat ini (tambahkan caption sebagai nama mata kuliah, opsional).\n"
    "2. Pilih format ringkasan melalui tombol *HTML / PDF / Keduanya*.\n"
    "3. Tunggu ±1–2 menit hingga ringkasan, flashcard, dan quiz poll dikirim.\n\n"
    "Ketik /bantuan untuk panduan lengkap atau /riwayat untuk melihat materi terakhir."
)

BANTUAN_MESSAGE = (
    "*Panduan Study Bot*\n\n"
    "*Daftar perintah:*\n"
    "• /start — Sapaan dan gambaran cara pakai\n"
    "• /gabung `[Mata Kuliah]` — Gabungkan 2–5 file `.pptx` jadi 1 paket belajar\n"
    "• /batal — Batalkan mode `/gabung` yang aktif\n"
    "• /riwayat — Daftar 10 materi terakhir yang tersimpan\n"
    "• /kuota — Cek sisa batas pemakaian harian\n"
    "• /bantuan — Menampilkan panduan ini\n"
    "• /id — Menampilkan ID Telegram kamu\n\n"
    "*Ketentuan file:*\n"
    "• Format yang didukung: hanya `.pptx` (bukan `.ppt`, PDF, atau `.docx`)\n"
    "• Ukuran maksimal file: 20 MB (batas unduh Telegram Bot API)\n"
    "• Tambahkan caption saat mengirim file untuk nama mata kuliah (default: `Umum`)\n"
    "• Satu materi diproses pada satu waktu"
)

FALLBACK_ALLOWED_MESSAGE = (
    "Kirim langsung file PowerPoint berekstensi `.pptx` ke chat ini untuk mulai memproses materi.\n"
    "Kamu juga bisa menambahkan caption sebagai nama mata kuliah (opsional).\n\n"
    "Ketik /bantuan untuk panduan lengkap atau /riwayat untuk melihat materi terakhir."
)


def prune_expired_jobs(
    pending_jobs: dict[str, PendingJob],
    *,
    max_age_minutes: int = PENDING_JOB_TTL_MINUTES,
    now: datetime | None = None,
) -> int:
    """Remove pending format-selection jobs older than `max_age_minutes`."""
    cutoff = (now or datetime.now()) - timedelta(minutes=max_age_minutes)
    expired_ids = [
        job_id
        for job_id, job in pending_jobs.items()
        if job.created_at < cutoff
    ]
    for job_id in expired_ids:
        pending_jobs.pop(job_id, None)
    return len(expired_ids)


def validate_upload(filename: str | None, file_size: int | None) -> str | None:
    """Validate uploaded document extension and size.

    Returns an Indonesian user-facing error message if invalid, or None if valid.
    """
    if not filename or not filename.strip():
        return (
            "Nama file tidak terbaca. Pastikan kamu mengirim file PowerPoint "
            "berekstensi .pptx."
        )

    suffix = Path(filename).suffix.lower()
    if suffix == ".ppt":
        return (
            "Format .ppt lama belum didukung. "
            "Simpan dulu file tersebut sebagai .pptx di PowerPoint atau LibreOffice "
            "(Save As -> PowerPoint Presentation (.pptx)), lalu kirim lagi ke sini."
        )

    if suffix != ".pptx":
        shown_ext = suffix if suffix else "(tanpa ekstensi)"
        return (
            f"Format file {shown_ext} belum didukung. "
            "Saat ini bot hanya menerima file PowerPoint berekstensi .pptx."
        )

    if file_size is not None and file_size > MAX_TELEGRAM_DOWNLOAD_BYTES:
        size_mb = file_size / (1024 * 1024)
        return (
            f"Ukuran file ({size_mb:.1f} MB) melebihi batas unduh Telegram Bot API (20 MB). "
            "Coba kompres gambar di dalam PPT atau pecah menjadi beberapa bagian, lalu kirim lagi."
        )

    return None


def build_format_keyboard(job_id: str) -> InlineKeyboardMarkup:
    """Build inline buttons [HTML] [PDF] [Keduanya] for a pending upload."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("HTML", callback_data=f"fmt:{job_id}:html"),
                InlineKeyboardButton("PDF", callback_data=f"fmt:{job_id}:pdf"),
                InlineKeyboardButton("Keduanya", callback_data=f"fmt:{job_id}:both"),
            ]
        ]
    )


def build_podcast_keyboard(podcast_id: str) -> InlineKeyboardMarkup:
    """Build inline `[Buat Podcast]` button offered after study package delivery."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🎙️ Buat Podcast", callback_data=f"pod:{podcast_id}"
                )
            ]
        ]
    )


def build_merge_keyboard(can_finish: bool) -> InlineKeyboardMarkup:
    """Build inline buttons for active `/gabung` multi-PPTX session."""
    buttons: list[InlineKeyboardButton] = []
    if can_finish:
        buttons.append(
            InlineKeyboardButton("✅ Selesai & Pilih Format", callback_data="merge:done")
        )
    buttons.append(InlineKeyboardButton("❌ Batal", callback_data="merge:cancel"))
    return InlineKeyboardMarkup([buttons])


async def _ensure_allowed(update: Update) -> bool:
    """Check whether the incoming update comes from an authorized user."""
    user = update.effective_user
    user_id = user.id if user is not None else None

    if is_allowed(user_id):
        return True

    logger.info("Akses ditolak untuk user_id=%s", user_id)
    if update.effective_message is not None:
        await update.effective_message.reply_text(UNAUTHORIZED_MESSAGE)
    return False


async def _safe_edit_status(query, text: str) -> None:
    """Edit the callback status message safely without crashing on network errors."""
    try:
        await query.edit_message_text(text)
    except TelegramError:
        logger.warning(
            "Gagal memperbarui pesan status ke Telegram (kemungkinan jaringan putus).",
            exc_info=True,
        )


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Reply with the sender's Telegram user ID (open to anyone)."""
    user = update.effective_user
    message = update.effective_message
    if user is None or message is None:
        return

    logger.info("Perintah /id diminta oleh user_id=%s", user.id)
    await message.reply_text(
        f"ID Telegram kamu: <code>{user.id}</code>",
        parse_mode=ParseMode.HTML,
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start command (restricted to allowed users)."""
    if not await _ensure_allowed(update):
        return

    if update.effective_message is not None:
        await update.effective_message.reply_text(
            START_MESSAGE,
            parse_mode=ParseMode.MARKDOWN,
        )


async def bantuan_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /bantuan command (restricted to allowed users)."""
    if not await _ensure_allowed(update):
        return

    if update.effective_message is not None:
        await update.effective_message.reply_text(
            BANTUAN_MESSAGE,
            parse_mode=ParseMode.MARKDOWN,
        )


def _check_user_quota(
    user_id: int, context: ContextTypes.DEFAULT_TYPE
) -> QuotaStatus | None:
    """Return user's `QuotaStatus` if a tracker is configured in `bot_data`."""
    tracker: DailyQuotaTracker | None = context.bot_data.get("quota_tracker")
    if tracker is None:
        return None
    settings = context.bot_data.get("settings")
    daily_limit = settings.daily_limit_per_user if settings is not None else 0
    return tracker.check_quota(
        user_id,
        limit=daily_limit,
        is_admin_user=is_admin(user_id),
    )


async def kuota_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /kuota command: display the user's daily quota status (Phase 8.3)."""
    if not await _ensure_allowed(update):
        return

    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return

    status = _check_user_quota(user.id, context)
    if status is None:
        status = QuotaStatus(
            allowed=True, used=0, limit=0, remaining=None, is_unlimited=True
        )
    await message.reply_text(
        format_quota_status_message(status),
        parse_mode=ParseMode.HTML,
    )


async def riwayat_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /riwayat command: list the 10 most recent locally saved materials."""
    if not await _ensure_allowed(update):
        return

    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return

    storage: MaterialStorage | None = context.bot_data.get("storage")
    if storage is None:
        settings = context.bot_data.get("settings")
        data_dir = settings.data_dir if settings is not None else BASE_DIR / "data"
        storage = MaterialStorage(data_dir)

    entries = storage.read_history(limit=10, user_id=user.id)
    if not entries:
        await message.reply_text(
            "Belum ada riwayat materi yang tersimpan.\n"
            "Kirim file .pptx ke chat ini untuk membuat paket belajar pertamamu!"
        )
        return

    lines = [f"<b>Riwayat {len(entries)} Materi Terakhir</b>", ""]
    for idx, entry in enumerate(entries, start=1):
        meta_parts = [html.escape(entry.course_name), entry.timestamp_label]
        if entry.formats:
            meta_parts.append("/".join(entry.formats))
        if entry.flashcard_count is not None:
            meta_parts.append(f"{entry.flashcard_count} kartu")
        if entry.quiz_count is not None:
            meta_parts.append(f"{entry.quiz_count} kuis")

        lines.append(
            f"{idx}. <b>{html.escape(entry.title)}</b>\n"
            f"    <i>{' • '.join(meta_parts)}</i>"
        )

    await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def gabung_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Start multi-PPTX merge mode (`/gabung [Mata Kuliah]`) (Phase 8.2)."""
    if not await _ensure_allowed(update):
        return

    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return

    args = getattr(context, "args", None) or []
    course_name = " ".join(args).strip() or "Umum"

    merge_sessions: dict[int, MergeSession] = context.bot_data.setdefault(
        "merge_sessions", {}
    )
    merge_sessions[user.id] = MergeSession(
        user_id=user.id,
        chat_id=message.chat_id,
        course_name=course_name,
        files=[],
        created_at=datetime.now(),
    )

    await message.reply_text(
        f"<b>Mode Gabung PPT aktif!</b>\n"
        f"• <b>Mata kuliah:</b> {html.escape(course_name)}\n\n"
        f"Kirim 2 sampai {MAX_MERGE_FILES} file <code>.pptx</code> secara berurutan. "
        "Setelah minimal 2 file terkumpul, klik tombol <b>Selesai &amp; Pilih Format</b> "
        "(atau ketik /batal untuk membatalkan).",
        parse_mode=ParseMode.HTML,
        reply_markup=build_merge_keyboard(can_finish=False),
    )


async def batal_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Cancel an active `/gabung` session if present."""
    if not await _ensure_allowed(update):
        return

    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return

    merge_sessions: dict[int, MergeSession] = context.bot_data.setdefault(
        "merge_sessions", {}
    )
    if merge_sessions.pop(user.id, None) is not None:
        await message.reply_text("Mode gabung PPT dibatalkan.")
    else:
        await message.reply_text("Tidak ada mode gabung yang sedang aktif.")


async def merge_callback_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle `[Selesai & Pilih Format]` and `[Batal]` buttons for `/gabung`."""
    query = update.callback_query
    user = update.effective_user
    if query is None:
        return

    user_id = user.id if user is not None else None
    if not is_allowed(user_id):
        await query.answer("Maaf, bot ini hanya untuk penggunaan pribadi.", show_alert=True)
        return

    assert user is not None
    action = (query.data or "").split(":", 1)[-1]
    merge_sessions: dict[int, MergeSession] = context.bot_data.setdefault(
        "merge_sessions", {}
    )
    session = merge_sessions.get(user.id)

    if action == "cancel":
        merge_sessions.pop(user.id, None)
        await query.answer("Mode gabung dibatalkan.")
        await _safe_edit_status(query, "Mode gabung PPT dibatalkan.")
        return

    if action != "done":
        await query.answer("Aksi tidak dikenali.", show_alert=True)
        return

    if session is None:
        await query.answer("Sesi gabung sudah selesai atau tidak ditemukan.", show_alert=True)
        return

    if len(session.files) < 2:
        await query.answer(
            "Kirim minimal 2 file .pptx terlebih dahulu sebelum menggabungkan.",
            show_alert=True,
        )
        return

    merge_sessions.pop(user.id, None)
    await query.answer("Siap! Pilih format ringkasan.")

    job_id = uuid4().hex[:10]
    pending_jobs: dict[str, PendingJob] = context.bot_data.setdefault(
        "pending_jobs", {}
    )
    prune_expired_jobs(pending_jobs)

    files_tuple = tuple(session.files)
    summary_name = f"Gabungan {len(files_tuple)} PPT"
    pending_jobs[job_id] = PendingJob(
        job_id=job_id,
        user_id=user.id,
        chat_id=session.chat_id,
        file_id=files_tuple[0].file_id,
        file_name=summary_name,
        file_size=sum(f.file_size or 0 for f in files_tuple),
        course_name=session.course_name,
        created_at=datetime.now(),
        files=files_tuple,
    )

    file_list_lines = "\n".join(
        f"  {idx}. {html.escape(f.file_name)}"
        for idx, f in enumerate(files_tuple, start=1)
    )
    prompt_html = (
        f"<b>{len(files_tuple)} materi siap digabungkan! Mau ringkasan dalam format apa?</b>\n\n"
        f"• <b>Mata kuliah:</b> {html.escape(session.course_name)}\n"
        f"• <b>Daftar file:</b>\n{file_list_lines}"
    )
    try:
        await query.edit_message_text(
            prompt_html,
            parse_mode=ParseMode.HTML,
            reply_markup=build_format_keyboard(job_id),
        )
    except TelegramError:
        await context.bot.send_message(
            chat_id=session.chat_id,
            text=prompt_html,
            parse_mode=ParseMode.HTML,
            reply_markup=build_format_keyboard(job_id),
        )


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Accept `.pptx` upload, validate it, and prompt for summary format."""
    if not await _ensure_allowed(update):
        return

    message = update.effective_message
    user = update.effective_user
    if message is None or message.document is None or user is None:
        return

    pipeline: StudyPipeline | None = context.bot_data.get("pipeline")
    if pipeline is not None and pipeline.is_busy:
        await message.reply_text(
            "Masih memproses materi sebelumnya. Mohon tunggu hingga selesai ya."
        )
        return

    quota_status = _check_user_quota(user.id, context)
    if quota_status is not None and not quota_status.allowed:
        logger.info(
            "Kuota harian tercapai untuk user_id=%s (%d/%d)",
            user.id,
            quota_status.used,
            quota_status.limit,
        )
        await message.reply_text(format_quota_exceeded_message(quota_status))
        return

    document = message.document
    original_name = document.file_name or ""
    validation_error = validate_upload(original_name, document.file_size)
    if validation_error is not None:
        logger.info(
            "Upload ditolak (file=%s, size=%s): %s",
            original_name,
            document.file_size,
            validation_error,
        )
        await message.reply_text(validation_error)
        return

    course_name = (message.caption or "").strip() or "Umum"
    chat_id = message.chat_id

    # If user is in active `/gabung` mode, collect files into the merge session.
    merge_sessions: dict[int, MergeSession] = context.bot_data.setdefault(
        "merge_sessions", {}
    )
    active_merge = merge_sessions.get(user.id)
    if active_merge is not None:
        if len(active_merge.files) >= MAX_MERGE_FILES:
            await message.reply_text(
                f"Maksimal {MAX_MERGE_FILES} file per penggabungan sudah tercapai. "
                "Klik tombol Selesai & Pilih Format atau ketik /batal.",
                reply_markup=build_merge_keyboard(can_finish=True),
            )
            return

        if active_merge.course_name == "Umum" and (message.caption or "").strip():
            active_merge.course_name = (message.caption or "").strip()

        active_merge.files.append(
            PendingFile(
                file_id=document.file_id,
                file_name=original_name,
                file_size=document.file_size,
            )
        )
        count = len(active_merge.files)
        listed = "\n".join(
            f"  {idx}. {html.escape(f.file_name)}"
            for idx, f in enumerate(active_merge.files, start=1)
        )
        hint = (
            "Klik <b>Selesai &amp; Pilih Format</b> jika semua file sudah masuk, atau kirim file berikutnya."
            if count >= 2
            else "Kirim minimal 1 file <code>.pptx</code> lagi untuk digabungkan."
        )
        await message.reply_text(
            f"<b>File ke-{count} ditambahkan ke sesi gabung</b>\n"
            f"• <b>Mata kuliah:</b> {html.escape(active_merge.course_name)}\n"
            f"• <b>Antrean ({count}/{MAX_MERGE_FILES}):</b>\n{listed}\n\n"
            f"{hint}",
            parse_mode=ParseMode.HTML,
            reply_markup=build_merge_keyboard(can_finish=count >= 2),
        )
        return

    job_id = uuid4().hex[:10]

    pending_jobs: dict[str, PendingJob] = context.bot_data.setdefault(
        "pending_jobs", {}
    )
    prune_expired_jobs(pending_jobs)
    pending_jobs[job_id] = PendingJob(
        job_id=job_id,
        user_id=user.id,
        chat_id=chat_id,
        file_id=document.file_id,
        file_name=original_name,
        file_size=document.file_size,
        course_name=course_name,
        created_at=datetime.now(),
    )

    logger.info(
        "Materi diterima (job_id=%s, file='%s', course='%s', user_id=%s)",
        job_id,
        original_name,
        course_name,
        user.id,
    )

    prompt_html = (
        "<b>Materi diterima. Mau ringkasan dalam format apa?</b>\n\n"
        f"• <b>File:</b> {html.escape(original_name)}\n"
        f"• <b>Mata kuliah:</b> {html.escape(course_name)}"
    )
    await message.reply_text(
        prompt_html,
        parse_mode=ParseMode.HTML,
        reply_markup=build_format_keyboard(job_id),
    )


async def format_callback_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle inline format button clicks (`[HTML] [PDF] [Keduanya]`)."""
    query = update.callback_query
    user = update.effective_user
    if query is None:
        return

    user_id = user.id if user is not None else None
    if not is_allowed(user_id):
        logger.info("Callback ditolak untuk user_id=%s", user_id)
        await query.answer("Maaf, bot ini hanya untuk penggunaan pribadi.", show_alert=True)
        return

    data = query.data or ""
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "fmt" or parts[2] not in VALID_FORMATS:
        await query.answer("Pilihan format tidak dikenali.", show_alert=True)
        return

    _, job_id, chosen_format = parts
    output_format = cast(OutputFormat, chosen_format)

    pending_jobs: dict[str, PendingJob] = context.bot_data.setdefault(
        "pending_jobs", {}
    )
    prune_expired_jobs(pending_jobs)
    job = pending_jobs.get(job_id)
    if job is None:
        await query.answer(
            "Permintaan ini sudah diproses atau kedaluwarsa. Kirim ulang file jika perlu.",
            show_alert=True,
        )
        return

    pipeline: StudyPipeline | None = context.bot_data.get("pipeline")
    if pipeline is None:
        await query.answer("Pipeline belum siap. Silakan restart bot.", show_alert=True)
        return

    if pipeline.is_busy:
        await query.answer(
            "Masih memproses materi sebelumnya. Tunggu sampai selesai ya.",
            show_alert=True,
        )
        return

    quota_status = _check_user_quota(job.user_id, context)
    if quota_status is not None and not quota_status.allowed:
        await query.answer(
            "Batas pemakaian harianmu sudah tercapai.", show_alert=True
        )
        await _safe_edit_status(query, format_quota_exceeded_message(quota_status))
        return

    # Claim the job atomically before starting async work.
    pending_jobs.pop(job_id, None)
    try:
        await query.answer("Pilihan diterima! Memulai proses...")
    except TelegramError:
        logger.debug("Gagal menjawab callback query (lanjut memproses).", exc_info=True)

    async def status_callback(status_text: str) -> None:
        await _safe_edit_status(query, status_text)

    async def _download_file(file_id: str, dest_path: Path) -> None:
        tg_file = await context.bot.get_file(file_id)
        await tg_file.download_to_drive(custom_path=str(dest_path))

    try:
        if job.is_multi_file:
            batch_items = [
                (
                    pf.file_name,
                    lambda dest, fid=pf.file_id: _download_file(fid, dest),
                )
                for pf in job.all_files
            ]
            result = await pipeline.process_batch(
                bot=context.bot,
                chat_id=job.chat_id,
                user_id=job.user_id,
                course_name=job.course_name,
                items=batch_items,
                output_format=output_format,
                status_callback=status_callback,
            )
        else:
            result = await pipeline.process(
                bot=context.bot,
                chat_id=job.chat_id,
                user_id=job.user_id,
                course_name=job.course_name,
                original_filename=job.file_name,
                output_format=output_format,
                download_fn=lambda dest: _download_file(job.file_id, dest),
                status_callback=status_callback,
            )
    except PipelineBusyError as exc:
        pending_jobs[job_id] = job
        await _safe_edit_status(query, str(exc))
        return
    except PPTXExtractionError as exc:
        logger.warning("Ekstraksi PPTX gagal (job=%s): %s", job_id, exc)
        await _safe_edit_status(query, f"Gagal membaca file PowerPoint: {exc}")
        return
    except LLMQuotaError as exc:
        logger.warning("Kuota Gemini habis (job=%s): %s", job_id, exc)
        await _safe_edit_status(query, str(exc))
        return
    except LLMError as exc:
        logger.error("Error LLM (job=%s): %s", job_id, exc)
        await _safe_edit_status(query, f"Gagal menganalisis materi dengan AI: {exc}")
        return
    except PDFRenderError as exc:
        logger.error("Error render PDF (job=%s): %s", job_id, exc)
        await _safe_edit_status(query, f"Gagal membuat file PDF: {exc}")
        return
    except (TimedOut, TimeoutError):
        logger.exception("Timeout saat memproses job=%s.", job_id)
        await _safe_edit_status(
            query,
            "Koneksi habis waktu (timeout) saat memproses atau mengirim materi. "
            "Pastikan internet stabil lalu coba kirim ulang ya.",
        )
        return
    except (NetworkError, ConnectionError):
        logger.exception("Jaringan terputus saat memproses job=%s.", job_id)
        await _safe_edit_status(
            query,
            "Koneksi jaringan terputus saat berkomunikasi dengan server. "
            "Periksa koneksi internet/Wi-Fi lalu coba kirim ulang.",
        )
        return
    except TelegramError:
        logger.exception("Error Telegram saat memproses job=%s.", job_id)
        await _safe_edit_status(
            query,
            "Terjadi kendala saat berkomunikasi dengan Telegram (unduh/kirim file). "
            "Periksa koneksi internet lalu coba kirim ulang.",
        )
        return
    except Exception:
        logger.exception("Error tak terduga saat memproses job=%s.", job_id)
        await _safe_edit_status(
            query,
            "Maaf, terjadi kendala teknis saat memproses materi. "
            "Detail error sudah dicatat di log.",
        )
        return

    await status_callback(
        f"✅ Selesai memproses {job.file_name} ({job.course_name})."
    )

    tracker: DailyQuotaTracker | None = context.bot_data.get("quota_tracker")
    if tracker is not None:
        tracker.record_usage(job.user_id)

    pod_id = uuid4().hex[:10]
    podcast_jobs: dict[str, PodcastJob] = context.bot_data.setdefault(
        "podcast_jobs", {}
    )
    # Prune old podcast button references (> 24 hours).
    pod_cutoff = datetime.now() - timedelta(hours=PODCAST_JOB_TTL_HOURS)
    for stale_id in [k for k, v in podcast_jobs.items() if v.created_at < pod_cutoff]:
        podcast_jobs.pop(stale_id, None)

    podcast_jobs[pod_id] = PodcastJob(
        podcast_id=pod_id,
        user_id=job.user_id,
        chat_id=job.chat_id,
        material_dir=result.paths.folder,
        course_name=result.paths.course_name,
        title=result.package.judul_materi,
        created_at=datetime.now(),
    )

    completion_html = format_completion_message(result, base_dir=BASE_DIR)
    try:
        await context.bot.send_message(
            chat_id=job.chat_id,
            text=completion_html,
            parse_mode=ParseMode.HTML,
            reply_markup=build_podcast_keyboard(pod_id),
        )
    except TelegramError:
        logger.exception("Gagal mengirim pesan ringkasan akhir untuk job=%s.", job_id)


async def podcast_callback_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle inline `[Buat Podcast]` button clicks (Phase 7 / FR-22..FR-25)."""
    query = update.callback_query
    user = update.effective_user
    if query is None:
        return

    user_id = user.id if user is not None else None
    if not is_allowed(user_id):
        logger.info("Callback podcast ditolak untuk user_id=%s", user_id)
        await query.answer("Maaf, bot ini hanya untuk penggunaan pribadi.", show_alert=True)
        return

    data = query.data or ""
    parts = data.split(":")
    if len(parts) != 2 or parts[0] != "pod":
        await query.answer("Permintaan podcast tidak dikenali.", show_alert=True)
        return

    pod_id = parts[1]
    podcast_jobs: dict[str, PodcastJob] = context.bot_data.setdefault(
        "podcast_jobs", {}
    )
    job = podcast_jobs.get(pod_id)
    if job is None:
        await query.answer(
            "Tombol podcast sudah kedaluwarsa atau sudah diproses.", show_alert=True
        )
        return

    pipeline: StudyPipeline | None = context.bot_data.get("pipeline")
    podcast_lock: asyncio.Lock = context.bot_data.setdefault(
        "podcast_lock", asyncio.Lock()
    )
    if (pipeline is not None and pipeline.is_busy) or podcast_lock.locked():
        await query.answer(
            "Masih ada proses lain yang berjalan. Tunggu sampai selesai ya.",
            show_alert=True,
        )
        return

    generator: PodcastGenerator | None = context.bot_data.get("podcast_generator")
    if generator is None:
        await query.answer(
            "Generator podcast belum siap. Silakan restart bot.", show_alert=True
        )
        return

    podcast_jobs.pop(pod_id, None)
    try:
        await query.answer("Memulai pembuatan podcast...")
    except TelegramError:
        logger.debug("Gagal menjawab callback podcast (lanjut memproses).", exc_info=True)

    # Remove inline button from completion message while preserving its text,
    # and send a dedicated status message for podcast progress.
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except TelegramError:
        pass

    status_msg = await context.bot.send_message(
        chat_id=job.chat_id,
        text="🎙️ (1/3) Menyusun skrip dialog podcast dengan AI…",
    )

    async def update_status(text: str) -> None:
        try:
            await status_msg.edit_text(text)
        except TelegramError:
            logger.warning("Gagal memperbarui status podcast.", exc_info=True)

    settings = context.bot_data.get("settings")
    target_minutes = settings.podcast_target_minutes if settings is not None else 6

    async with podcast_lock:
        try:
            loop = asyncio.get_running_loop()

            def on_stage(stage: str) -> None:
                if stage == "tts":
                    asyncio.run_coroutine_threadsafe(
                        update_status(
                            "🔊 (2/3) Mengubah skrip menjadi audio dua suara (Ardi & Gadis)…"
                        ),
                        loop,
                    )

            pod_result = await asyncio.to_thread(
                generator.generate,
                job.material_dir,
                course_name=job.course_name,
                target_minutes=target_minutes,
                on_stage=on_stage,
            )

            await update_status("📤 (3/3) Mengirim file podcast MP3 & skrip dialog…")

            sent_count = await deliver_podcast(
                bot=context.bot,
                chat_id=job.chat_id,
                title=pod_result.script.judul_episode,
                performer=f"Study Bot ({job.course_name})",
                audio_paths=pod_result.audio_paths,
                script_path=pod_result.script_path,
            )
        except TTSError as exc:
            logger.error("Error TTS podcast (pod_id=%s): %s", pod_id, exc)
            await update_status(f"Gagal membuat suara podcast: {exc}")
            return
        except PodcastError as exc:
            logger.error("Error podcast (pod_id=%s): %s", pod_id, exc)
            await update_status(f"Gagal memproses podcast: {exc}")
            return
        except LLMQuotaError as exc:
            logger.warning("Kuota Gemini habis saat membuat podcast: %s", exc)
            await update_status(str(exc))
            return
        except LLMError as exc:
            logger.error("Error LLM saat membuat skrip podcast: %s", exc)
            await update_status(f"Gagal membuat skrip podcast dengan AI: {exc}")
            return
        except (TimedOut, TimeoutError):
            logger.exception("Timeout saat membuat/mengirim podcast.")
            await update_status(
                "Koneksi habis waktu (timeout) saat membuat atau mengirim podcast. "
                "Coba lagi saat jaringan lebih stabil ya."
            )
            return
        except (NetworkError, ConnectionError):
            logger.exception("Jaringan terputus saat membuat/mengirim podcast.")
            await update_status(
                "Koneksi jaringan terputus saat memproses podcast. "
                "Periksa koneksi internet lalu coba lagi."
            )
            return
        except TelegramError:
            logger.exception("Error Telegram saat mengirim podcast.")
            await update_status(
                "Gagal mengirim file podcast ke Telegram. File tetap tersimpan di folder lokal laptop."
            )
            return
        except Exception:
            logger.exception("Error tak terduga saat membuat podcast.")
            await update_status(
                "Maaf, terjadi kendala teknis saat membuat podcast. Detail error sudah dicatat di log."
            )
            return

    await update_status(
        f"✅ Podcast selesai! ({sent_count} file audio, "
        f"{len(pod_result.script.dialog)} giliran dialog, "
        f"estimasi ±{pod_result.estimated_minutes} menit)."
    )


async def fallback_message_handler(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle non-command, non-document messages while enforcing access control."""
    if not await _ensure_allowed(update):
        return

    if update.effective_message is not None:
        await update.effective_message.reply_text(
            FALLBACK_ALLOWED_MESSAGE,
            parse_mode=ParseMode.MARKDOWN,
        )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log uncaught exceptions and notify authorized users cleanly."""
    logger.error(
        "Terjadi error saat memproses update.",
        exc_info=context.error,
    )

    if isinstance(update, Update) and update.effective_message is not None:
        user = update.effective_user
        if user is not None and is_allowed(user.id):
            try:
                await update.effective_message.reply_text(
                    "Maaf, terjadi kendala teknis saat memproses permintaanmu. "
                    "Detail error sudah dicatat di log."
                )
            except Exception:
                logger.exception("Gagal mengirim pesan error ke pengguna.")
