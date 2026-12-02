"""PowerPoint (.pptx) extraction module.

Extracts slide titles, body text, grouped shapes (recursively), tables, and
speaker notes in slide order, marks image-heavy/low-text slides, and renders a
clean Markdown representation (`extracted.md`) for debugging and LLM input.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import BadZipFile

from PIL import Image, UnidentifiedImageError
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.exc import PackageNotFoundError
from pptx.shapes.base import BaseShape

logger = logging.getLogger(__name__)

LOW_TEXT_MARKER = "[slide ini kebanyakan gambar/diagram]"
MIN_TOTAL_TEXT_CHARS = 25
MIN_BODY_TEXT_CHARS_WITH_VISUAL = 20

MIN_VISION_IMAGE_WIDTH = 180
MIN_VISION_IMAGE_HEIGHT = 120
MAX_VISION_IMAGE_DIMENSION = 1280
VISION_JPEG_QUALITY = 82

_WINDOWS_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_COLLAPSE_RE = re.compile(r"\s+")


class PPTXExtractionError(Exception):
    """Raised when a `.pptx` file cannot be read or extracted."""


@dataclass(frozen=True)
class SlideImage:
    """Optimized raster image extracted from a slide for Gemini Vision."""

    slide_number: int
    index_on_slide: int
    mime_type: str
    data: bytes
    width: int
    height: int


@dataclass(frozen=True)
class SlideContent:
    """Extracted structured content for a single slide."""

    number: int
    title: str
    texts: tuple[str, ...] = field(default_factory=tuple)
    tables: tuple[tuple[tuple[str, ...], ...], ...] = field(default_factory=tuple)
    notes: str = ""
    is_low_text: bool = False
    has_visual: bool = False
    images: tuple[SlideImage, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ExtractionResult:
    """Complete extraction output for a presentation."""

    source_filename: str
    slides: tuple[SlideContent, ...]

    @property
    def total_slides(self) -> int:
        return len(self.slides)

    @property
    def low_text_slide_numbers(self) -> list[int]:
        return [slide.number for slide in self.slides if slide.is_low_text]

    @property
    def low_text_count(self) -> int:
        return len(self.low_text_slide_numbers)

    @property
    def total_text_chars(self) -> int:
        """Total non-whitespace characters extracted across all slides."""
        total = 0
        for slide in self.slides:
            total += _char_count(slide.title)
            total += sum(_char_count(t) for t in slide.texts)
            total += sum(
                _char_count(cell)
                for table in slide.tables
                for row in table
                for cell in row
            )
            total += _char_count(slide.notes)
        return total

    @property
    def all_images(self) -> tuple[SlideImage, ...]:
        """All unique, optimized slide images extracted across the deck."""
        return tuple(img for slide in self.slides for img in slide.images)

    def select_vision_images(self, *, max_images: int = 8) -> list[SlideImage]:
        """Select up to `max_images` prioritizing low-text (image-heavy) slides."""
        if max_images <= 0:
            return []

        low_text_imgs = [
            img
            for slide in self.slides
            if slide.is_low_text
            for img in slide.images
        ]
        other_imgs = [
            img
            for slide in self.slides
            if not slide.is_low_text
            for img in slide.images
        ]

        chosen = low_text_imgs[:max_images]
        remaining = max_images - len(chosen)
        if remaining > 0:
            chosen.extend(other_imgs[:remaining])

        chosen.sort(key=lambda img: (img.slide_number, img.index_on_slide))
        return chosen

    def to_markdown(self) -> str:
        """Render the extracted slides into clean Markdown (`extracted.md`)."""
        lines: list[str] = [
            f"# Ekstraksi Materi: {self.source_filename}",
            "",
            f"- Total slide: {self.total_slides}",
        ]
        if self.low_text_count > 0:
            slide_nums = ", ".join(str(n) for n in self.low_text_slide_numbers)
            lines.append(
                f"- Slide minim teks (kemungkinan gambar/diagram): "
                f"{self.low_text_count} (Slide {slide_nums})"
            )
        else:
            lines.append("- Slide minim teks (kemungkinan gambar/diagram): 0")

        for slide in self.slides:
            lines.append("")
            lines.append("---")
            lines.append("")
            if slide.title:
                lines.append(f"## Slide {slide.number}: {slide.title}")
            else:
                lines.append(f"## Slide {slide.number}")

            if slide.is_low_text:
                lines.append("")
                lines.append(LOW_TEXT_MARKER)

            if slide.texts:
                lines.append("")
                lines.extend(slide.texts)

            for table_idx, table in enumerate(slide.tables, start=1):
                lines.append("")
                if len(slide.tables) > 1:
                    lines.append(f"### Tabel {table_idx}")
                else:
                    lines.append("### Tabel")
                lines.append("")
                lines.extend(_format_markdown_table(table))

            if slide.notes:
                lines.append("")
                lines.append("### Catatan Pembicara")
                lines.append("")
                lines.append(slide.notes)

        lines.append("")
        return "\n".join(lines)


def sanitize_name(name: str, *, fallback: str = "materi", max_length: int = 80) -> str:
    """Sanitize a filename or folder component for Windows compatibility."""
    cleaned = _WINDOWS_FORBIDDEN_RE.sub("_", name.strip())
    cleaned = _WHITESPACE_COLLAPSE_RE.sub("_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = cleaned.strip(" ._")
    if not cleaned:
        return fallback
    return cleaned[:max_length].rstrip(" ._(-") or fallback


def _clean_text(text: str) -> str:
    """Normalize internal whitespace while preserving meaningful text."""
    return _WHITESPACE_COLLAPSE_RE.sub(" ", text).strip()


def _extract_text_frame_lines(shape: BaseShape) -> list[str]:
    """Extract non-empty paragraphs from a shape's text frame."""
    lines: list[str] = []
    if not shape.has_text_frame:
        return lines

    for paragraph in shape.text_frame.paragraphs:
        text = _clean_text(paragraph.text)
        if not text:
            continue
        level = max(0, int(paragraph.level or 0))
        if level > 0:
            indent = "  " * level
            lines.append(f"{indent}- {text}")
        else:
            lines.append(text)
    return lines


def _extract_table(shape: BaseShape) -> tuple[tuple[str, ...], ...] | None:
    """Extract table cell contents as a 2D tuple of strings."""
    if not shape.has_table:
        return None

    rows: list[tuple[str, ...]] = []
    for row in shape.table.rows:
        cells = tuple(_clean_text(cell.text) for cell in row.cells)
        if any(cells):
            rows.append(cells)
    return tuple(rows) if rows else None


def _is_visual_shape(shape: BaseShape) -> bool:
    """Return True if a shape is a picture, chart, media, or diagram."""
    try:
        shape_type = shape.shape_type
    except Exception:
        shape_type = None

    if shape_type in {
        MSO_SHAPE_TYPE.PICTURE,
        MSO_SHAPE_TYPE.CHART,
        MSO_SHAPE_TYPE.MEDIA,
        MSO_SHAPE_TYPE.DIAGRAM,
        MSO_SHAPE_TYPE.LINKED_PICTURE,
    }:
        return True

    try:
        if getattr(shape, "has_chart", False):
            return True
    except Exception:
        pass

    return False


def _extract_slide_image(
    shape: BaseShape,
    *,
    slide_number: int,
    index_on_slide: int,
    seen_hashes: set[str],
    min_width: int = MIN_VISION_IMAGE_WIDTH,
    min_height: int = MIN_VISION_IMAGE_HEIGHT,
) -> SlideImage | None:
    """Extract, deduplicate, filter tiny icons, and compress a picture shape to JPEG."""
    try:
        blob = shape.image.blob
    except Exception:
        return None

    if not blob:
        return None

    digest = hashlib.sha256(blob).hexdigest()
    if digest in seen_hashes:
        return None

    try:
        with Image.open(io.BytesIO(blob)) as opened:
            width, height = opened.size
            if width < min_width or height < min_height:
                return None

            seen_hashes.add(digest)

            img = opened.copy()
            if max(img.width, img.height) > MAX_VISION_IMAGE_DIMENSION:
                img.thumbnail(
                    (MAX_VISION_IMAGE_DIMENSION, MAX_VISION_IMAGE_DIMENSION),
                    Image.Resampling.LANCZOS,
                )

            if img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            ):
                rgba = img.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[-1])
                rgb = background
            else:
                rgb = img.convert("RGB")

            out_buf = io.BytesIO()
            rgb.save(
                out_buf,
                format="JPEG",
                quality=VISION_JPEG_QUALITY,
                optimize=True,
            )
            return SlideImage(
                slide_number=slide_number,
                index_on_slide=index_on_slide,
                mime_type="image/jpeg",
                data=out_buf.getvalue(),
                width=rgb.width,
                height=rgb.height,
            )
    except (UnidentifiedImageError, OSError, ValueError):
        logger.debug(
            "Melewati gambar yang tidak dapat dibaca Pillow pada slide %d.",
            slide_number,
        )
        return None


def _walk_shapes(
    shapes,
    *,
    slide_number: int,
    title_shape_id: int | None,
    texts: list[str],
    tables: list[tuple[tuple[str, ...], ...]],
    visual_flag: list[bool],
    images: list[SlideImage],
    seen_image_hashes: set[str],
    extract_images: bool,
    min_image_width: int,
    min_image_height: int,
) -> None:
    """Recursively inspect shapes, including nested grouped shapes."""
    for shape in shapes:
        if title_shape_id is not None and shape.shape_id == title_shape_id:
            continue

        try:
            shape_type = shape.shape_type
        except Exception:
            shape_type = None

        if shape_type == MSO_SHAPE_TYPE.GROUP:
            _walk_shapes(
                shape.shapes,
                slide_number=slide_number,
                title_shape_id=None,
                texts=texts,
                tables=tables,
                visual_flag=visual_flag,
                images=images,
                seen_image_hashes=seen_image_hashes,
                extract_images=extract_images,
                min_image_width=min_image_width,
                min_image_height=min_image_height,
            )
            continue

        if _is_visual_shape(shape):
            visual_flag[0] = True

        if extract_images and shape_type == MSO_SHAPE_TYPE.PICTURE:
            extracted_img = _extract_slide_image(
                shape,
                slide_number=slide_number,
                index_on_slide=len(images) + 1,
                seen_hashes=seen_image_hashes,
                min_width=min_image_width,
                min_height=min_image_height,
            )
            if extracted_img is not None:
                images.append(extracted_img)

        if shape.has_table:
            table_data = _extract_table(shape)
            if table_data:
                tables.append(table_data)
            continue

        if shape.has_text_frame:
            texts.extend(_extract_text_frame_lines(shape))


def _escape_md_cell(value: str) -> str:
    return value.replace("|", "\\|")


def _format_markdown_table(table: tuple[tuple[str, ...], ...]) -> list[str]:
    """Format a 2D table tuple as a GitHub-flavored Markdown table."""
    if not table:
        return []

    num_cols = max(len(row) for row in table)
    normalized = [
        [_escape_md_cell(row[i] if i < len(row) else "") for i in range(num_cols)]
        for row in table
    ]
    header = normalized[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in range(num_cols)) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return lines


def _extract_notes(slide) -> str:
    """Extract speaker notes from a slide if present."""
    try:
        if not slide.has_notes_slide:
            return ""
        notes_frame = slide.notes_slide.notes_text_frame
        if notes_frame is None:
            return ""
        paragraphs = [
            _clean_text(p.text) for p in notes_frame.paragraphs if _clean_text(p.text)
        ]
        return "\n".join(paragraphs)
    except Exception:
        return ""


def _char_count(text: str) -> int:
    return len("".join(text.split()))


def extract_pptx(
    pptx_path: Path,
    *,
    output_md_path: Path | None = None,
    source_filename: str | None = None,
    extract_images: bool = True,
    min_image_width: int = MIN_VISION_IMAGE_WIDTH,
    min_image_height: int = MIN_VISION_IMAGE_HEIGHT,
) -> ExtractionResult:
    """Extract text, tables, grouped shapes, and notes from a `.pptx` file.

    Args:
        pptx_path: Path to the `.pptx` file on disk.
        output_md_path: Optional path to write `extracted.md`.
        source_filename: Optional original filename for Markdown header.

    Returns:
        `ExtractionResult` containing per-slide content and summary metadata.

    Raises:
        PPTXExtractionError: If the file is missing, unreadable, or invalid.
    """
    path = Path(pptx_path)
    if not path.exists() or not path.is_file():
        raise PPTXExtractionError("File PowerPoint tidak ditemukan di penyimpanan lokal.")

    if path.suffix.lower() != ".pptx":
        raise PPTXExtractionError(
            "Format file tidak didukung. Hanya file .pptx yang dapat diekstrak."
        )

    try:
        presentation = Presentation(str(path))
    except (BadZipFile, PackageNotFoundError, KeyError, ValueError) as exc:
        raise PPTXExtractionError(
            "File .pptx tampak rusak, tidak valid, atau diproteksi kata sandi."
        ) from exc
    except Exception as exc:
        raise PPTXExtractionError(
            "Gagal membaca file .pptx. Pastikan file dapat dibuka normal di PowerPoint."
        ) from exc

    extracted_slides: list[SlideContent] = []
    seen_image_hashes: set[str] = set()
    for index, slide in enumerate(presentation.slides, start=1):
        title_shape = slide.shapes.title
        title = ""
        title_shape_id: int | None = None
        if title_shape is not None and title_shape.has_text_frame:
            title = _clean_text(title_shape.text_frame.text)
            title_shape_id = title_shape.shape_id

        texts: list[str] = []
        tables: list[tuple[tuple[str, ...], ...]] = []
        visual_flag = [False]
        slide_images: list[SlideImage] = []

        _walk_shapes(
            slide.shapes,
            slide_number=index,
            title_shape_id=title_shape_id,
            texts=texts,
            tables=tables,
            visual_flag=visual_flag,
            images=slide_images,
            seen_image_hashes=seen_image_hashes,
            extract_images=extract_images,
            min_image_width=min_image_width,
            min_image_height=min_image_height,
        )

        notes = _extract_notes(slide)

        body_chars = (
            sum(_char_count(t) for t in texts)
            + sum(_char_count(cell) for table in tables for row in table for cell in row)
            + _char_count(notes)
        )
        total_chars = _char_count(title) + body_chars
        has_visual = visual_flag[0]

        is_low_text = (total_chars < MIN_TOTAL_TEXT_CHARS) or (
            has_visual and body_chars < MIN_BODY_TEXT_CHARS_WITH_VISUAL
        )

        extracted_slides.append(
            SlideContent(
                number=index,
                title=title,
                texts=tuple(texts),
                tables=tuple(tables),
                notes=notes,
                is_low_text=is_low_text,
                has_visual=has_visual,
                images=tuple(slide_images),
            )
        )

    if not extracted_slides:
        raise PPTXExtractionError("File .pptx tidak memiliki slide sama sekali.")

    result = ExtractionResult(
        source_filename=source_filename or path.name,
        slides=tuple(extracted_slides),
    )

    if output_md_path is not None:
        out_path = Path(output_md_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(result.to_markdown(), encoding="utf-8")

    return result


def merge_extractions(
    results: list[ExtractionResult],
    *,
    combined_name: str | None = None,
    output_md_path: Path | None = None,
) -> ExtractionResult:
    """Combine multiple `ExtractionResult` objects into one sequentially numbered deck (Phase 8.2)."""
    if not results:
        raise PPTXExtractionError("Tidak ada file PPTX untuk digabungkan.")

    merged_slides: list[SlideContent] = []
    next_number = 1

    for res in results:
        file_label = Path(res.source_filename).stem
        for slide in res.slides:
            prefixed_title = (
                f"[{file_label}] {slide.title}"
                if slide.title
                else f"[{file_label}] Slide {slide.number}"
            )
            reindexed_images = tuple(
                SlideImage(
                    slide_number=next_number,
                    index_on_slide=img.index_on_slide,
                    mime_type=img.mime_type,
                    data=img.data,
                    width=img.width,
                    height=img.height,
                )
                for img in slide.images
            )
            merged_slides.append(
                SlideContent(
                    number=next_number,
                    title=prefixed_title,
                    texts=slide.texts,
                    tables=slide.tables,
                    notes=slide.notes,
                    is_low_text=slide.is_low_text,
                    has_visual=slide.has_visual,
                    images=reindexed_images,
                )
            )
            next_number += 1

    source_label = combined_name or f"Gabungan_{len(results)}_PPT.pptx"
    merged = ExtractionResult(
        source_filename=source_label,
        slides=tuple(merged_slides),
    )

    if output_md_path is not None:
        out_path = Path(output_md_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(merged.to_markdown(), encoding="utf-8")

    return merged
