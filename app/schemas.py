"""Pydantic data schemas and validators for LLM study package output."""

from __future__ import annotations

from collections import Counter
import math
from typing import Literal

from pydantic import BaseModel, field_validator


def _require_non_empty(value: str, field_label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"Field '{field_label}' tidak boleh kosong.")
    return cleaned


class SummarySection(BaseModel):
    judul: str
    poin_penting: list[str]
    penjelasan: str

    @field_validator("judul", "penjelasan")
    @classmethod
    def _validate_non_empty_text(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)

    @field_validator("poin_penting")
    @classmethod
    def _validate_poin_penting(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip() for item in values if item and item.strip()]
        if not cleaned:
            raise ValueError("Bagian ringkasan harus memiliki minimal 1 poin penting.")
        return cleaned


class Ringkasan(BaseModel):
    gambaran_umum: str
    bagian: list[SummarySection]
    kesimpulan: str

    @field_validator("gambaran_umum", "kesimpulan")
    @classmethod
    def _validate_non_empty_text(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)

    @field_validator("bagian")
    @classmethod
    def _validate_bagian(cls, values: list[SummarySection]) -> list[SummarySection]:
        if not values:
            raise ValueError("Ringkasan harus memiliki minimal 1 bagian.")
        return values


class GlossaryItem(BaseModel):
    istilah: str
    arti: str

    @field_validator("istilah", "arti")
    @classmethod
    def _validate_non_empty_text(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class FlashcardItem(BaseModel):
    pertanyaan: str
    jawaban: str

    @field_validator("pertanyaan", "jawaban")
    @classmethod
    def _validate_non_empty_text(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)


class QuizItem(BaseModel):
    pertanyaan: str
    opsi: list[str]
    index_benar: int
    penjelasan: str

    @field_validator("pertanyaan", "penjelasan")
    @classmethod
    def _validate_non_empty_text(cls, value: str, info) -> str:
        return _require_non_empty(value, info.field_name)

    @field_validator("opsi")
    @classmethod
    def _validate_opsi(cls, values: list[str]) -> list[str]:
        cleaned = [opt.strip() for opt in values if opt is not None]
        if len(cleaned) != 5:
            raise ValueError(
                f"Quiz harus memiliki tepat 5 opsi jawaban (A-E), ditemukan {len(cleaned)}."
            )
        if any(not opt for opt in cleaned):
            raise ValueError("Semua opsi quiz harus berisi teks dan tidak boleh kosong.")

        normalized = [opt.casefold() for opt in cleaned]
        if len(set(normalized)) != 5:
            raise ValueError("Opsi jawaban quiz tidak boleh ada yang duplikat.")

        lengths = [len(opt) for opt in cleaned]
        min_len = min(lengths)
        max_len = max(lengths)
        if max_len > max(int(min_len * 2.5), min_len + 35):
            raise ValueError(
                f"Panjang opsi jawaban A-E tidak seimbang (terpendek {min_len} karakter, "
                f"terpanjang {max_len} karakter). Buat kelima opsi setara panjangnya."
            )
        return cleaned

    @field_validator("index_benar")
    @classmethod
    def _validate_index_benar(cls, value: int) -> int:
        if not (0 <= value <= 4):
            raise ValueError(
                f"index_benar harus antara 0 sampai 4 (opsi A-E), ditemukan {value}."
            )
        return value


def _validate_flashcard_list(cards: list[FlashcardItem]) -> list[FlashcardItem]:
    if not (15 <= len(cards) <= 30):
        raise ValueError(
            f"Jumlah flashcard harus antara 15 sampai 30 kartu, ditemukan {len(cards)}."
        )
    return cards


def _validate_quiz_list(items: list[QuizItem]) -> list[QuizItem]:
    if not (8 <= len(items) <= 10):
        raise ValueError(
            f"Jumlah soal quiz harus antara 8 sampai 10 soal, ditemukan {len(items)}."
        )

    indices = [item.index_benar for item in items]
    counts = Counter(indices)
    unique_count = len(counts)
    max_allowed_same = math.ceil(len(items) * 0.5)

    if unique_count < 3:
        raise ValueError(
            "Distribusi index_benar quiz kurang tersebar (minimal gunakan 3 indeks berbeda dari 0..4)."
        )
    most_common_idx, most_common_freq = counts.most_common(1)[0]
    if most_common_freq > max_allowed_same:
        raise ValueError(
            f"Distribusi index_benar terlalu menumpuk di indeks {most_common_idx} "
            f"({most_common_freq}/{len(items)} soal; maksimal {max_allowed_same})."
        )
    return items


class StudyPackage(BaseModel):
    """Full structured study package returned by the main Gemini call."""

    judul_materi: str
    ringkasan: Ringkasan
    glosarium: list[GlossaryItem]
    flashcard: list[FlashcardItem]
    quiz: list[QuizItem]

    @field_validator("judul_materi")
    @classmethod
    def _validate_judul(cls, value: str) -> str:
        return _require_non_empty(value, "judul_materi")

    @field_validator("flashcard")
    @classmethod
    def _validate_flashcards(cls, values: list[FlashcardItem]) -> list[FlashcardItem]:
        return _validate_flashcard_list(values)

    @field_validator("quiz")
    @classmethod
    def _validate_quiz(cls, values: list[QuizItem]) -> list[QuizItem]:
        return _validate_quiz_list(values)


class SummaryPart(BaseModel):
    """Split-call schema for summary + glossary (FR-10 fallback)."""

    judul_materi: str
    ringkasan: Ringkasan
    glosarium: list[GlossaryItem]

    @field_validator("judul_materi")
    @classmethod
    def _validate_judul(cls, value: str) -> str:
        return _require_non_empty(value, "judul_materi")


class PracticePart(BaseModel):
    """Split-call schema for flashcards + quiz (FR-10 fallback)."""

    flashcard: list[FlashcardItem]
    quiz: list[QuizItem]

    @field_validator("flashcard")
    @classmethod
    def _validate_flashcards(cls, values: list[FlashcardItem]) -> list[FlashcardItem]:
        return _validate_flashcard_list(values)

    @field_validator("quiz")
    @classmethod
    def _validate_quiz(cls, values: list[QuizItem]) -> list[QuizItem]:
        return _validate_quiz_list(values)


class ChunkDigest(BaseModel):
    """Intermediate digest schema when splitting very long slide decks."""

    bagian: list[SummarySection]
    glosarium: list[GlossaryItem]

    @field_validator("bagian")
    @classmethod
    def _validate_bagian(cls, values: list[SummarySection]) -> list[SummarySection]:
        if not values:
            raise ValueError("Digest kelompok slide harus memiliki minimal 1 bagian.")
        return values


class DialogueLine(BaseModel):
    """Single spoken line in the two-speaker podcast script (FR-22)."""

    speaker: Literal["A", "B"]
    text: str

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return _require_non_empty(value, "text")


class PodcastScript(BaseModel):
    """Validated two-speaker podcast dialogue script generated by Gemini (FR-22)."""

    judul_episode: str
    dialog: list[DialogueLine]

    @field_validator("judul_episode")
    @classmethod
    def _validate_judul_episode(cls, value: str) -> str:
        return _require_non_empty(value, "judul_episode")

    @field_validator("dialog")
    @classmethod
    def _validate_dialog(cls, values: list[DialogueLine]) -> list[DialogueLine]:
        if len(values) < 6:
            raise ValueError(
                f"Skrip dialog podcast minimal 6 baris percakapan, ditemukan {len(values)}."
            )
        speakers = {line.speaker for line in values}
        if speakers != {"A", "B"}:
            raise ValueError(
                "Skrip dialog podcast harus melibatkan kedua pembicara (speaker A dan speaker B)."
            )
        return values

    def to_dialogue_dicts(self) -> list[dict[str, str]]:
        """Return dialogue as `[{speaker: 'A'|'B', text: '...'}]` per FR-22."""
        return [{"speaker": line.speaker, "text": line.text} for line in self.dialog]

    def total_words(self) -> int:
        return sum(len(line.text.split()) for line in self.dialog)

    def to_markdown(self, *, course_name: str = "Umum") -> str:
        """Render the dialogue script into a readable `podcast_script.md`."""
        speaker_names = {"A": "Ardi (Host A)", "B": "Gadis (Host B)"}
        lines = [
            f"# Skrip Podcast: {self.judul_episode}",
            "",
            f"- Mata kuliah: {course_name}",
            f"- Jumlah giliran dialog: {len(self.dialog)}",
            f"- Estimasi jumlah kata: {self.total_words()} kata",
            "",
            "---",
            "",
        ]
        for idx, turn in enumerate(self.dialog, start=1):
            label = speaker_names.get(turn.speaker, f"Speaker {turn.speaker}")
            lines.append(f"**{idx}. {label}:** {turn.text}")
            lines.append("")
        return "\n".join(lines)
