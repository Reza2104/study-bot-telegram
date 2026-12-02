"""Gemini LLM client with structured JSON output, validation retry, backoff, and chunking."""

from __future__ import annotations

import logging
import re
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, ValidationError

from app.config import Settings, load_settings
from app.pptx_extract import SlideImage
from app.prompts import (
    CHUNK_DIGEST_PROMPT,
    FULL_STUDY_PACKAGE_PROMPT,
    PODCAST_SCRIPT_PROMPT,
    PRACTICE_ONLY_PROMPT,
    RETRY_FEEDBACK_TEMPLATE,
    SUMMARY_ONLY_PROMPT,
    SYSTEM_INSTRUCTION,
    VISION_ADDENDUM_PROMPT,
)
from app.schemas import (
    ChunkDigest,
    PodcastScript,
    PracticePart,
    StudyPackage,
    SummaryPart,
)

logger = logging.getLogger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)

DEFAULT_MAX_SINGLE_CALL_CHARS = 45_000
DEFAULT_MAX_CHUNK_CHARS = 25_000
DEFAULT_TEMPERATURE = 0.2
DEFAULT_MAX_OUTPUT_TOKENS = 16_384
DEFAULT_HTTP_TIMEOUT_MS = 90_000

_SLIDE_SPLIT_RE = re.compile(r"(?=\n---\n\n## Slide \d+)")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```$", re.DOTALL | re.IGNORECASE)


class LLMError(Exception):
    """Base exception for Gemini LLM processing errors."""


class LLMQuotaError(LLMError):
    """Raised when Gemini API free-tier quota or rate limit is exhausted."""


class LLMValidationError(LLMError):
    """Raised when Gemini output repeatedly fails JSON/Pydantic validation."""


def clean_json_text(raw_text: str) -> str:
    """Strip accidental markdown code fences around JSON output."""
    text = (raw_text or "").strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def split_markdown_by_slides(
    markdown: str,
    *,
    max_chars_per_chunk: int = DEFAULT_MAX_CHUNK_CHARS,
) -> list[str]:
    """Split `extracted.md` into slide-aligned chunks for very long presentations."""
    text = markdown.strip()
    if not text:
        return []
    if len(text) <= max_chars_per_chunk:
        return [text]

    parts = [p.strip() for p in _SLIDE_SPLIT_RE.split(text) if p.strip()]
    if len(parts) <= 1:
        # Fallback: split on double newlines if standard slide separators are absent.
        parts = [p.strip() for p in text.split("\n\n") if p.strip()]

    chunks: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    for part in parts:
        part_len = len(part)
        if current_parts and (current_len + part_len + 2) > max_chars_per_chunk:
            chunks.append("\n\n".join(current_parts))
            current_parts = [part]
            current_len = part_len
        else:
            current_parts.append(part)
            current_len += part_len + (2 if current_parts else 0)

    if current_parts:
        chunks.append("\n\n".join(current_parts))

    return chunks


def _is_rate_limit_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code == 429:
        return True
    msg = str(exc).lower()
    return "resource_exhausted" in msg or "rate limit" in msg or "quota" in msg or "429" in msg


def _is_transient_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code in {500, 502, 503, 504}:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    msg = str(exc).lower()
    return "timed out" in msg or "temporarily unavailable" in msg or "overloaded" in msg


def _format_digests_as_material(digests: list[ChunkDigest]) -> str:
    """Combine chunk digests into consolidated Markdown text for final synthesis."""
    lines: list[str] = ["# Gabungan Ringkasan Kelompok Slide", ""]
    seen_terms: set[str] = set()
    glossary_lines: list[str] = []

    for idx, digest in enumerate(digests, start=1):
        lines.append(f"## Kelompok {idx}")
        for section in digest.bagian:
            lines.append(f"### {section.judul}")
            for poin in section.poin_penting:
                lines.append(f"- {poin}")
            lines.append("")
            lines.append(section.penjelasan)
            lines.append("")

        for item in digest.glosarium:
            key = item.istilah.casefold()
            if key not in seen_terms:
                seen_terms.add(key)
                glossary_lines.append(f"- **{item.istilah}**: {item.arti}")

    if glossary_lines:
        lines.append("## Glosarium Terkumpul")
        lines.extend(glossary_lines)

    return "\n".join(lines).strip()


def build_multimodal_contents(
    prompt: str,
    slide_images: Sequence[SlideImage] | None = None,
) -> str | list[object]:
    """Build plain text or multimodal `[prompt, label, Part, ...]` payload for Gemini."""
    if not slide_images:
        return prompt

    parts: list[object] = [prompt]
    for img in slide_images:
        parts.append(
            f"Gambar dari Slide {img.slide_number} (gambar #{img.index_on_slide}):"
        )
        parts.append(
            genai_types.Part.from_bytes(
                data=img.data,
                mime_type=img.mime_type,
            )
        )
    return parts


def _append_vision_addendum(
    prompt: str,
    slide_images: Sequence[SlideImage] | None,
) -> str:
    if not slide_images:
        return prompt
    slide_nums = sorted({img.slide_number for img in slide_images})
    slide_list = ", ".join(str(n) for n in slide_nums)
    return prompt + VISION_ADDENDUM_PROMPT.format(
        image_count=len(slide_images),
        slide_list=slide_list,
    )


class GeminiStudyClient:
    """Wrapper around `google-genai` for generating validated `StudyPackage` JSON."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        max_single_call_chars: int = DEFAULT_MAX_SINGLE_CALL_CHARS,
        max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
        validation_retries: int = 2,
        rate_limit_retries: int = 3,
        initial_backoff_seconds: float = 2.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        raw_generator: Callable[[str, type[BaseModel]], str] | None = None,
        multimodal_generator: (
            Callable[[str, Sequence[SlideImage], type[BaseModel]], str] | None
        ) = None,
    ) -> None:
        self.model = model
        self.max_single_call_chars = max_single_call_chars
        self.max_chunk_chars = max_chunk_chars
        self.validation_retries = validation_retries
        self.rate_limit_retries = rate_limit_retries
        self.initial_backoff_seconds = initial_backoff_seconds
        self._sleep = sleep_fn
        self._raw_generator = raw_generator
        self._multimodal_generator = multimodal_generator
        if raw_generator is not None or multimodal_generator is not None:
            self._client = None
        else:
            self._client = genai.Client(
                api_key=api_key,
                http_options=genai_types.HttpOptions(
                    timeout=DEFAULT_HTTP_TIMEOUT_MS,
                    retry_options=genai_types.HttpRetryOptions(attempts=1),
                ),
            )

    @classmethod
    def from_settings(cls, settings: Settings) -> GeminiStudyClient:
        return cls(api_key=settings.gemini_api_key, model=settings.gemini_model)

    def _call_api_once(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        *,
        slide_images: Sequence[SlideImage] | None = None,
    ) -> str:
        """Perform a single Gemini API call requesting structured JSON output."""
        images_tuple = tuple(slide_images or ())
        if self._multimodal_generator is not None:
            return self._multimodal_generator(prompt, images_tuple, schema_cls)
        if self._raw_generator is not None:
            return self._raw_generator(prompt, schema_cls)

        assert self._client is not None
        config = genai_types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=DEFAULT_TEMPERATURE,
            max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
            response_mime_type="application/json",
            response_schema=schema_cls,
        )
        contents = build_multimodal_contents(prompt, images_tuple)
        response = self._client.models.generate_content(
            model=self.model,
            contents=contents,
            config=config,
        )
        text = getattr(response, "text", None)
        if not text:
            raise LLMValidationError("Respons Gemini kosong (tidak ada teks JSON yang dikembalikan).")
        return text

    def _call_with_backoff(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        *,
        slide_images: Sequence[SlideImage] | None = None,
    ) -> str:
        """Invoke Gemini with exponential backoff on rate limits and transient errors."""
        attempt = 0
        while True:
            try:
                return self._call_api_once(
                    prompt, schema_cls, slide_images=slide_images
                )
            except LLMError:
                raise
            except Exception as exc:
                is_rate_limit = _is_rate_limit_error(exc)
                is_transient = _is_transient_error(exc)
                code = getattr(exc, "code", None)

                if is_rate_limit or is_transient:
                    if attempt < self.rate_limit_retries:
                        delay = self.initial_backoff_seconds * (2 ** attempt)
                        logger.warning(
                            "Gemini API %s (attempt %d/%d). Menunggu %.1f detik sebelum retry...",
                            "rate limit/kuota" if is_rate_limit else "error sementara",
                            attempt + 1,
                            self.rate_limit_retries,
                            delay,
                        )
                        self._sleep(delay)
                        attempt += 1
                        continue

                    if is_rate_limit:
                        raise LLMQuotaError(
                            "Kuota gratis Gemini API sedang habis atau terkena batas kecepatan (rate limit). "
                            "Silakan tunggu beberapa menit atau coba lagi nanti."
                        ) from exc

                    raise LLMError(
                        "Server Gemini sedang sibuk atau koneksi timeout setelah beberapa percobaan. "
                        "Silakan coba lagi sebentar lagi."
                    ) from exc

                if isinstance(exc, genai_errors.ClientError) or code in {400, 401, 403, 404}:
                    if code in {401, 403}:
                        raise LLMError(
                            "API key Gemini ditolak atau tidak memiliki izin. "
                            "Periksa kembali GEMINI_API_KEY di file .env."
                        ) from exc
                    if code == 404:
                        raise LLMError(
                            f"Model Gemini '{self.model}' tidak ditemukan atau tidak tersedia. "
                            "Periksa kembali GEMINI_MODEL di file .env."
                        ) from exc

                raise LLMError(
                    f"Gagal menghubungi Gemini API ({type(exc).__name__}). "
                    "Detail error telah dicatat di log."
                ) from exc

    def _generate_validated(
        self,
        base_prompt: str,
        schema_cls: type[TModel],
        *,
        slide_images: Sequence[SlideImage] | None = None,
    ) -> TModel:
        """Generate structured output and validate with Pydantic, retrying on invalid JSON."""
        last_error: Exception | None = None
        prompt = base_prompt

        for attempt in range(self.validation_retries + 1):
            raw_text = self._call_with_backoff(
                prompt, schema_cls, slide_images=slide_images
            )
            cleaned = clean_json_text(raw_text)
            try:
                return schema_cls.model_validate_json(cleaned)
            except (ValidationError, ValueError) as exc:
                last_error = exc
                logger.warning(
                    "Validasi JSON %s gagal (percobaan %d/%d): %s",
                    schema_cls.__name__,
                    attempt + 1,
                    self.validation_retries + 1,
                    exc,
                )
                if attempt < self.validation_retries:
                    prompt = base_prompt + RETRY_FEEDBACK_TEMPLATE.format(
                        error_message=str(exc)
                    )

        raise LLMValidationError(
            f"Output AI belum memenuhi format JSON yang valid setelah "
            f"{self.validation_retries + 1} percobaan ({last_error})."
        ) from last_error

    def _generate_split(
        self,
        content: str,
        *,
        course_name: str,
        slide_images: Sequence[SlideImage] | None = None,
    ) -> StudyPackage:
        """Fallback FR-10: generate summary/glossary and flashcard/quiz in two separate calls."""
        logger.info("Menjalankan fallback pemecahan panggilan (ringkasan + latihan terpisah)...")
        summary_prompt = _append_vision_addendum(
            SUMMARY_ONLY_PROMPT.format(course_name=course_name, content=content),
            slide_images,
        )
        practice_prompt = _append_vision_addendum(
            PRACTICE_ONLY_PROMPT.format(course_name=course_name, content=content),
            slide_images,
        )
        summary_part = self._generate_validated(
            summary_prompt, SummaryPart, slide_images=slide_images
        )
        practice_part = self._generate_validated(
            practice_prompt, PracticePart, slide_images=slide_images
        )
        return StudyPackage(
            judul_materi=summary_part.judul_materi,
            ringkasan=summary_part.ringkasan,
            glosarium=summary_part.glosarium,
            flashcard=practice_part.flashcard,
            quiz=practice_part.quiz,
        )

    def _generate_chunked(
        self,
        markdown_content: str,
        *,
        course_name: str,
        slide_images: Sequence[SlideImage] | None = None,
    ) -> StudyPackage:
        """Handle very long slide decks by digesting slide groups then synthesizing."""
        chunks = split_markdown_by_slides(
            markdown_content,
            max_chars_per_chunk=self.max_chunk_chars,
        )
        logger.info(
            "Materi panjang (%d karakter) dipecah menjadi %d kelompok slide.",
            len(markdown_content),
            len(chunks),
        )
        digests: list[ChunkDigest] = []
        for idx, chunk in enumerate(chunks, start=1):
            prompt = CHUNK_DIGEST_PROMPT.format(
                chunk_index=idx,
                total_chunks=len(chunks),
                course_name=course_name,
                content=chunk,
            )
            digests.append(self._generate_validated(prompt, ChunkDigest))

        consolidated = _format_digests_as_material(digests)
        final_prompt = _append_vision_addendum(
            FULL_STUDY_PACKAGE_PROMPT.format(
                course_name=course_name, content=consolidated
            ),
            slide_images,
        )
        try:
            return self._generate_validated(
                final_prompt, StudyPackage, slide_images=slide_images
            )
        except LLMValidationError:
            return self._generate_split(
                consolidated, course_name=course_name, slide_images=slide_images
            )

    def generate_study_package(
        self,
        markdown_content: str,
        *,
        course_name: str = "Umum",
        slide_images: Sequence[SlideImage] | None = None,
    ) -> StudyPackage:
        """Generate a validated `StudyPackage` from extracted slide Markdown + optional Vision images."""
        cleaned_content = markdown_content.strip()
        images_tuple = tuple(slide_images or ())
        if not cleaned_content and not images_tuple:
            raise LLMError("Teks materi kosong, tidak ada konten yang bisa dianalisis oleh AI.")

        if len(cleaned_content) > self.max_single_call_chars:
            return self._generate_chunked(
                cleaned_content, course_name=course_name, slide_images=images_tuple
            )

        primary_prompt = _append_vision_addendum(
            FULL_STUDY_PACKAGE_PROMPT.format(
                course_name=course_name,
                content=cleaned_content,
            ),
            images_tuple,
        )
        try:
            return self._generate_validated(
                primary_prompt, StudyPackage, slide_images=images_tuple
            )
        except LLMValidationError:
            logger.warning(
                "Panggilan utama gagal validasi setelah retry; mencoba pemecahan panggilan (FR-10)."
            )
            return self._generate_split(
                cleaned_content, course_name=course_name, slide_images=images_tuple
            )

    def generate_podcast_script(
        self,
        material_content: str,
        *,
        course_name: str = "Umum",
        target_minutes: int = 6,
    ) -> PodcastScript:
        """Generate a validated two-speaker Indonesian podcast script (FR-22)."""
        cleaned = material_content.strip()
        if not cleaned:
            raise LLMError("Materi kosong, tidak bisa membuat skrip podcast.")

        clipped = cleaned[: self.max_single_call_chars]
        minutes = max(1, int(target_minutes))
        min_words = minutes * 120
        max_words = minutes * 155

        prompt = PODCAST_SCRIPT_PROMPT.format(
            course_name=course_name,
            target_minutes=minutes,
            min_words=min_words,
            max_words=max_words,
            content=clipped,
        )
        return self._generate_validated(prompt, PodcastScript)


def save_study_package(package: StudyPackage, output_path: Path) -> Path:
    """Persist a validated `StudyPackage` to `result.json` (UTF-8)."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        package.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return out


def _cli_main() -> None:
    """Manual Phase 3 test CLI: `python -m app.llm <extracted.md> [course_name]`."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    if len(sys.argv) < 2:
        print("Pemakaian: python -m app.llm <path_extracted.md> [nama_mata_kuliah]")
        sys.exit(1)

    md_path = Path(sys.argv[1])
    course = sys.argv[2] if len(sys.argv) >= 3 else "Umum"

    if not md_path.exists():
        print(f"File tidak ditemukan: {md_path}", file=sys.stderr)
        sys.exit(1)

    settings = load_settings()
    client = GeminiStudyClient.from_settings(settings)
    content = md_path.read_text(encoding="utf-8")

    package = client.generate_study_package(content, course_name=course)
    out_path = md_path.parent / "result.json"
    save_study_package(package, out_path)

    print(f"SUKSES! Disimpan ke: {out_path}")
    print(f"Judul     : {package.judul_materi}")
    print(f"Bagian    : {len(package.ringkasan.bagian)}")
    print(f"Glosarium : {len(package.glosarium)}")
    print(f"Flashcard : {len(package.flashcard)}")
    print(f"Quiz      : {len(package.quiz)}")


if __name__ == "__main__":
    _cli_main()
