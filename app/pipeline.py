"""End-to-end processing pipeline with single-process lock (FR-05)."""

from __future__ import annotations

import asyncio
import html
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from telegram import Bot

from app.config import BASE_DIR
from app.delivery import DeliveryReport, deliver_study_package
from app.llm import GeminiStudyClient, save_study_package
from app.pptx_extract import (
    ExtractionResult,
    PPTXExtractionError,
    extract_pptx,
    merge_extractions,
    sanitize_name,
)
from app.render_flashcards import render_flashcards_html
from app.render_html import render_summary_html
from app.render_pdf import render_html_file_to_pdf, render_summary_pdf
from app.schemas import StudyPackage
from app.storage import MaterialPaths, MaterialStorage, OutputFormat

logger = logging.getLogger(__name__)

MIN_DECK_TEXT_CHARS = 30

StatusCallback = Callable[[str], Awaitable[None]]
DownloadCallback = Callable[[Path], Awaitable[None]]


class PipelineBusyError(Exception):
    """Raised when a new presentation arrives while another is still being processed."""


@dataclass(frozen=True)
class PendingFile:
    """Single Telegram `.pptx` file descriptor inside a pending job."""

    file_id: str
    file_name: str
    file_size: int | None


@dataclass(frozen=True)
class PendingJob:
    """Metadata for one or more uploaded `.pptx` files waiting for format selection."""

    job_id: str
    user_id: int
    chat_id: int
    file_id: str
    file_name: str
    file_size: int | None
    course_name: str
    created_at: datetime
    files: tuple[PendingFile, ...] = ()

    @property
    def all_files(self) -> tuple[PendingFile, ...]:
        if self.files:
            return self.files
        return (
            PendingFile(
                file_id=self.file_id,
                file_name=self.file_name,
                file_size=self.file_size,
            ),
        )

    @property
    def is_multi_file(self) -> bool:
        return len(self.all_files) > 1


@dataclass(frozen=True)
class PipelineResult:
    """Aggregated result of a completed end-to-end study package run."""

    paths: MaterialPaths
    extraction: ExtractionResult
    package: StudyPackage
    delivery: DeliveryReport
    output_format: OutputFormat
    documents: tuple[Path, ...]
    vision_images_used: int = 0
    vision_slides: tuple[int, ...] = ()


class StudyPipeline:
    """Orchestrates download -> extract -> Gemini -> render -> store -> deliver."""

    def __init__(
        self,
        *,
        storage: MaterialStorage,
        llm_client: GeminiStudyClient,
        max_quiz_polls: int = 10,
        poll_delay_seconds: float = 1.0,
        enable_vision: bool = True,
        max_vision_images: int = 8,
        deliver_fn=deliver_study_package,
    ) -> None:
        self.storage = storage
        self.llm_client = llm_client
        self.max_quiz_polls = max_quiz_polls
        self.poll_delay_seconds = poll_delay_seconds
        self.enable_vision = enable_vision
        self.max_vision_images = max_vision_images
        self._deliver_fn = deliver_fn
        self._lock = asyncio.Lock()

    @property
    def is_busy(self) -> bool:
        """Return True while a presentation is actively being processed."""
        return self._lock.locked()

    async def _safe_notify(
        self,
        status_callback: StatusCallback | None,
        text: str,
    ) -> None:
        if status_callback is None:
            return
        try:
            await status_callback(text)
        except Exception:
            logger.debug("Gagal memperbarui pesan status ke '%s'.", text, exc_info=True)

    def _render_outputs(
        self,
        *,
        package: StudyPackage,
        extraction: ExtractionResult,
        paths: MaterialPaths,
        output_format: OutputFormat,
        original_filename: str,
    ) -> list[tuple[Path, str]]:
        """Render summary (HTML/PDF/both) and flashcards synchronously."""
        documents: list[tuple[Path, str]] = []
        low_text = extraction.low_text_slide_numbers

        if output_format == "html":
            render_summary_html(
                package,
                course_name=paths.course_name,
                source_filename=original_filename,
                low_text_slides=low_text,
                output_path=paths.summary_html,
            )
            documents.append(
                (paths.summary_html, f"Ringkasan HTML — {package.judul_materi}")
            )
        elif output_format == "pdf":
            render_summary_pdf(
                package,
                paths.summary_pdf,
                course_name=paths.course_name,
                source_filename=original_filename,
                low_text_slides=low_text,
            )
            documents.append(
                (paths.summary_pdf, f"Ringkasan PDF — {package.judul_materi}")
            )
        elif output_format == "both":
            render_summary_html(
                package,
                course_name=paths.course_name,
                source_filename=original_filename,
                low_text_slides=low_text,
                output_path=paths.summary_html,
            )
            render_html_file_to_pdf(paths.summary_html, paths.summary_pdf)
            documents.append(
                (paths.summary_html, f"Ringkasan HTML — {package.judul_materi}")
            )
            documents.append(
                (paths.summary_pdf, f"Ringkasan PDF — {package.judul_materi}")
            )
        else:
            raise ValueError(f"Format output tidak dikenal: {output_format}")

        render_flashcards_html(
            package,
            course_name=paths.course_name,
            output_path=paths.flashcards_html,
        )
        documents.append(
            (
                paths.flashcards_html,
                f"Flashcard Interaktif ({len(package.flashcard)} kartu) — {package.judul_materi}",
            )
        )
        return documents

    async def process(
        self,
        *,
        bot: Bot,
        chat_id: int,
        user_id: int,
        course_name: str,
        original_filename: str,
        output_format: OutputFormat,
        download_fn: DownloadCallback,
        status_callback: StatusCallback | None = None,
    ) -> PipelineResult:
        """Run the full end-to-end pipeline guarded by a single-process lock."""
        if self._lock.locked():
            raise PipelineBusyError(
                "Masih memproses materi sebelumnya. Mohon tunggu hingga selesai ya."
            )

        async with self._lock:
            await self._safe_notify(
                status_callback,
                "⏳ (1/4) Membaca slide…",
            )
            paths = self.storage.create_session_paths(
                course_name=course_name,
                original_filename=original_filename,
                user_id=user_id,
            )

            try:
                await download_fn(paths.original_pptx)

                extraction = await asyncio.to_thread(
                    extract_pptx,
                    paths.original_pptx,
                    output_md_path=paths.extracted_md,
                    source_filename=original_filename,
                    extract_images=self.enable_vision,
                )

                vision_images = (
                    extraction.select_vision_images(max_images=self.max_vision_images)
                    if self.enable_vision
                    else []
                )

                if extraction.total_text_chars < MIN_DECK_TEXT_CHARS and not vision_images:
                    raise PPTXExtractionError(
                        "Slide pada file .pptx ini hampir tidak memiliki teks "
                        "maupun gambar yang dapat dibaca. Pastikan file berisi materi slide."
                    )
            except Exception:
                # Clean up incomplete session folder if download/extraction fails before AI stage.
                shutil.rmtree(paths.folder, ignore_errors=True)
                raise

            if vision_images:
                ai_status = (
                    f"🤖 (2/4) Menganalisis {extraction.total_slides} slide + "
                    f"{len(vision_images)} gambar/diagram dengan AI…"
                )
            else:
                ai_status = f"🤖 (2/4) Menganalisis {extraction.total_slides} slide dengan AI…"

            await self._safe_notify(status_callback, ai_status)
            markdown_text = extraction.to_markdown()
            package = await asyncio.to_thread(
                self.llm_client.generate_study_package,
                markdown_text,
                course_name=paths.course_name,
                slide_images=vision_images,
            )
            await asyncio.to_thread(save_study_package, package, paths.result_json)

            await self._safe_notify(
                status_callback,
                "📝 (3/4) Membuat file ringkasan & flashcard…",
            )
            documents = await asyncio.to_thread(
                self._render_outputs,
                package=package,
                extraction=extraction,
                paths=paths,
                output_format=output_format,
                original_filename=original_filename,
            )

            await self._safe_notify(
                status_callback,
                "📤 (4/4) Mengirim paket belajar & quiz poll…",
            )
            delivery = await self._deliver_fn(
                bot=bot,
                chat_id=chat_id,
                package=package,
                documents=documents,
                max_quiz_polls=self.max_quiz_polls,
                poll_delay_seconds=self.poll_delay_seconds,
            )

            vision_slide_nums = tuple(sorted({img.slide_number for img in vision_images}))
            logger.info(
                "Pipeline selesai: course='%s', file='%s', format=%s, slides=%d, "
                "low_text=%d, vision_imgs=%d, docs=%d, polls=%d, folder='%s'",
                paths.course_name,
                original_filename,
                output_format,
                extraction.total_slides,
                extraction.low_text_count,
                len(vision_images),
                delivery.documents_sent,
                delivery.polls_sent,
                paths.folder,
            )

            return PipelineResult(
                paths=paths,
                extraction=extraction,
                package=package,
                delivery=delivery,
                output_format=output_format,
                documents=tuple(doc_path for doc_path, _ in documents),
                vision_images_used=len(vision_images),
                vision_slides=vision_slide_nums,
            )

    async def process_batch(
        self,
        *,
        bot: Bot,
        chat_id: int,
        user_id: int,
        course_name: str,
        items: list[tuple[str, DownloadCallback]],
        output_format: OutputFormat,
        status_callback: StatusCallback | None = None,
    ) -> PipelineResult:
        """Process 2+ `.pptx` files merged into a single combined study package (Phase 8.2)."""
        if not items:
            raise PPTXExtractionError("Tidak ada file PPTX untuk digabungkan.")

        if len(items) == 1:
            filename, dl_fn = items[0]
            return await self.process(
                bot=bot,
                chat_id=chat_id,
                user_id=user_id,
                course_name=course_name,
                original_filename=filename,
                output_format=output_format,
                download_fn=dl_fn,
                status_callback=status_callback,
            )

        if self._lock.locked():
            raise PipelineBusyError(
                "Masih memproses materi sebelumnya. Mohon tunggu hingga selesai ya."
            )

        async with self._lock:
            combined_filename = f"Gabungan_{len(items)}_PPT.pptx"
            await self._safe_notify(
                status_callback,
                f"⏳ (1/4) Mengunduh dan membaca {len(items)} file slide…",
            )
            paths = self.storage.create_session_paths(
                course_name=course_name,
                original_filename=combined_filename,
                user_id=user_id,
            )

            try:
                per_file_results: list[ExtractionResult] = []
                for idx, (orig_name, dl_fn) in enumerate(items, start=1):
                    safe_stem = sanitize_name(
                        Path(orig_name).stem, fallback=f"materi_{idx}", max_length=35
                    )
                    local_path = paths.folder / f"{idx:02d}_{safe_stem}.pptx"
                    await dl_fn(local_path)
                    extracted = await asyncio.to_thread(
                        extract_pptx,
                        local_path,
                        source_filename=orig_name,
                        extract_images=self.enable_vision,
                    )
                    per_file_results.append(extracted)

                extraction = await asyncio.to_thread(
                    merge_extractions,
                    per_file_results,
                    combined_name=", ".join(name for name, _ in items),
                    output_md_path=paths.extracted_md,
                )

                vision_images = (
                    extraction.select_vision_images(max_images=self.max_vision_images)
                    if self.enable_vision
                    else []
                )

                if extraction.total_text_chars < MIN_DECK_TEXT_CHARS and not vision_images:
                    raise PPTXExtractionError(
                        "Gabungan file .pptx ini hampir tidak memiliki teks maupun gambar yang dapat dibaca."
                    )
            except Exception:
                shutil.rmtree(paths.folder, ignore_errors=True)
                raise

            if vision_images:
                ai_status = (
                    f"🤖 (2/4) Menganalisis gabungan {extraction.total_slides} slide "
                    f"({len(items)} file) + {len(vision_images)} gambar/diagram dengan AI…"
                )
            else:
                ai_status = (
                    f"🤖 (2/4) Menganalisis gabungan {extraction.total_slides} slide "
                    f"({len(items)} file) dengan AI…"
                )

            await self._safe_notify(status_callback, ai_status)
            package = await asyncio.to_thread(
                self.llm_client.generate_study_package,
                extraction.to_markdown(),
                course_name=paths.course_name,
                slide_images=vision_images,
            )
            await asyncio.to_thread(save_study_package, package, paths.result_json)

            await self._safe_notify(
                status_callback,
                "📝 (3/4) Membuat file ringkasan & flashcard gabungan…",
            )
            documents = await asyncio.to_thread(
                self._render_outputs,
                package=package,
                extraction=extraction,
                paths=paths,
                output_format=output_format,
                original_filename=extraction.source_filename,
            )

            await self._safe_notify(
                status_callback,
                "📤 (4/4) Mengirim paket belajar gabungan & quiz poll…",
            )
            delivery = await self._deliver_fn(
                bot=bot,
                chat_id=chat_id,
                package=package,
                documents=documents,
                max_quiz_polls=self.max_quiz_polls,
                poll_delay_seconds=self.poll_delay_seconds,
            )

            vision_slide_nums = tuple(sorted({img.slide_number for img in vision_images}))
            logger.info(
                "Pipeline gabungan selesai: course='%s', files=%d, slides=%d, "
                "vision_imgs=%d, docs=%d, polls=%d",
                paths.course_name,
                len(items),
                extraction.total_slides,
                len(vision_images),
                delivery.documents_sent,
                delivery.polls_sent,
            )

            return PipelineResult(
                paths=paths,
                extraction=extraction,
                package=package,
                delivery=delivery,
                output_format=output_format,
                documents=tuple(doc_path for doc_path, _ in documents),
                vision_images_used=len(vision_images),
                vision_slides=vision_slide_nums,
            )


def format_completion_message(
    result: PipelineResult,
    *,
    base_dir: Path = BASE_DIR,
) -> str:
    """Format the final Indonesian summary message after delivery completes (FR-07)."""
    try:
        rel_folder = result.paths.folder.relative_to(base_dir)
    except ValueError:
        rel_folder = result.paths.folder

    format_labels = {
        "html": "HTML",
        "pdf": "PDF",
        "both": "HTML + PDF",
    }
    fmt_label = format_labels.get(result.output_format, result.output_format.upper())

    lines = [
        "<b>Paket belajar selesai!</b>",
        "",
        f"• <b>Judul:</b> {html.escape(result.package.judul_materi)}",
        f"• <b>Mata kuliah:</b> {html.escape(result.paths.course_name)}",
        f"• <b>Format ringkasan:</b> {fmt_label}",
        f"• <b>Total slide:</b> {result.extraction.total_slides}",
        f"• <b>Flashcard:</b> {len(result.package.flashcard)} kartu",
        f"• <b>Quiz poll terkirim:</b> {result.delivery.polls_sent} soal",
    ]

    if result.vision_images_used > 0:
        v_slides = ", ".join(str(n) for n in result.vision_slides)
        lines.append(
            f"• <b>Gambar/diagram dibaca AI (Vision):</b> {result.vision_images_used} gambar "
            f"(Slide {v_slides})"
        )

    if result.extraction.low_text_count > 0:
        slide_nums = ", ".join(str(n) for n in result.extraction.low_text_slide_numbers)
        lines.append(
            f"• <b>Slide minim teks (gambar/diagram):</b> {result.extraction.low_text_count} "
            f"(Slide {slide_nums}) — cek juga slide aslinya ya."
        )

    if result.delivery.poll_errors > 0:
        lines.append(
            f"• <b>Catatan:</b> {result.delivery.poll_errors} quiz poll gagal terkirim "
            "(detail ada di log)."
        )

    lines.append(f"• <b>Tersimpan di:</b> <code>{html.escape(str(rel_folder))}</code>")
    return "\n".join(lines)
