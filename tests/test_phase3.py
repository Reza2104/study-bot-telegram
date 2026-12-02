"""Unit tests for Phase 3: Pydantic schemas, LLM retry/backoff, split fallback, and chunking."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.llm import (
    GeminiStudyClient,
    LLMQuotaError,
    clean_json_text,
    save_study_package,
    split_markdown_by_slides,
)
from app.schemas import ChunkDigest, PracticePart, StudyPackage, SummaryPart


def _make_valid_payload(
    *,
    num_flashcards: int = 16,
    num_quiz: int = 8,
    quiz_indices: list[int] | None = None,
) -> dict[str, Any]:
    if quiz_indices is None:
        quiz_indices = [i % 5 for i in range(num_quiz)]

    return {
        "judul_materi": "Pengelolaan Perbekalan Farmasi dalam Bencana",
        "ringkasan": {
            "gambaran_umum": (
                "Materi membahas pengelolaan obat dan alat kesehatan pada fase kesiapsiagaan, "
                "tanggap darurat, serta rehabilitasi pascabencana."
            ),
            "bagian": [
                {
                    "judul": "Kesiapsiagaan dan Tanggap Darurat",
                    "poin_penting": [
                        "Kesiapsiagaan melibatkan Dinkes Kab/Kota dan Provinsi.",
                        "Tanggap darurat menggunakan Rapid Health Assessment (RHA).",
                    ],
                    "penjelasan": (
                        "Pengelolaan obat dilakukan berjenjang mulai dari perencanaan prabencana "
                        "hingga pemenuhan cepat saat bencana berlangsung."
                    ),
                }
            ],
            "kesimpulan": (
                "Pengelolaan obat yang tepat sesuai FEFO/FIFO dan panduan WHO menjaga "
                "ketersediaan serta mutu pelayanan kesehatan saat bencana."
            ),
        },
        "glosarium": [
            {
                "istilah": "FEFO",
                "arti": "First Expired, First Out; obat dengan kedaluwarsa terdekat dikeluarkan lebih dulu.",
            }
        ],
        "flashcard": [
            {
                "pertanyaan": f"Apa poin penting konsep ke-{i} dalam pengelolaan obat bencana?",
                "jawaban": f"Penjelasan singkat konsep ke-{i} sesuai slide materi.",
            }
            for i in range(1, num_flashcards + 1)
        ],
        "quiz": [
            {
                "pertanyaan": f"Kasus lapangan nomor {i + 1}: posko bencana kekurangan stok obat. Tindakan paling tepat?",
                "opsi": [
                    f"Pilihan tindakan A untuk kasus {i + 1}",
                    f"Pilihan tindakan B untuk kasus {i + 1}",
                    f"Pilihan tindakan C untuk kasus {i + 1}",
                    f"Pilihan tindakan D untuk kasus {i + 1}",
                    f"Pilihan tindakan E untuk kasus {i + 1}",
                ],
                "index_benar": quiz_indices[i],
                "penjelasan": f"Penjelasan singkat untuk kasus {i + 1}.",
            }
            for i in range(num_quiz)
        ],
    }


class TestSchemas:
    def test_valid_study_package_passes(self) -> None:
        payload = _make_valid_payload()
        pkg = StudyPackage.model_validate(payload)
        assert pkg.judul_materi == "Pengelolaan Perbekalan Farmasi dalam Bencana"
        assert len(pkg.flashcard) == 16
        assert len(pkg.quiz) == 8

    def test_quiz_wrong_option_count_fails(self) -> None:
        payload = _make_valid_payload()
        payload["quiz"][0]["opsi"] = ["Opsi A", "Opsi B", "Opsi C", "Opsi D"]
        with pytest.raises(ValidationError, match="tepat 5 opsi"):
            StudyPackage.model_validate(payload)

    def test_quiz_duplicate_options_case_insensitive_fails(self) -> None:
        payload = _make_valid_payload()
        payload["quiz"][0]["opsi"] = [
            "Oralit sachet",
            "oralit sachet",
            "Antasida tablet",
            "Parasetamol tab",
            "Salep hidrokortison",
        ]
        with pytest.raises(ValidationError, match="duplikat"):
            StudyPackage.model_validate(payload)

    def test_quiz_unbalanced_option_lengths_fails(self) -> None:
        payload = _make_valid_payload()
        payload["quiz"][0]["opsi"] = [
            "FEFO",
            "FIFO",
            "RHA",
            "DOEN",
            "Melakukan pengeluaran obat berdasarkan tanggal kedaluwarsa yang paling dekat terlebih dahulu",
        ]
        with pytest.raises(ValidationError, match="tidak seimbang"):
            StudyPackage.model_validate(payload)

    @pytest.mark.parametrize("bad_idx", [-1, 5, 99])
    def test_quiz_invalid_index_benar_fails(self, bad_idx: int) -> None:
        payload = _make_valid_payload()
        payload["quiz"][0]["index_benar"] = bad_idx
        with pytest.raises(ValidationError, match="index_benar"):
            StudyPackage.model_validate(payload)

    def test_quiz_unbalanced_correct_index_fails(self) -> None:
        payload = _make_valid_payload(num_quiz=8, quiz_indices=[0] * 8)
        with pytest.raises(ValidationError, match="tersebar"):
            StudyPackage.model_validate(payload)

    @pytest.mark.parametrize("bad_count", [5, 14, 31])
    def test_flashcard_count_bounds_enforced(self, bad_count: int) -> None:
        payload = _make_valid_payload(num_flashcards=bad_count)
        with pytest.raises(ValidationError, match="15 sampai 30"):
            StudyPackage.model_validate(payload)

    @pytest.mark.parametrize("bad_count", [4, 7, 11])
    def test_quiz_count_bounds_enforced(self, bad_count: int) -> None:
        indices = [i % 4 for i in range(bad_count)]
        payload = _make_valid_payload(num_quiz=bad_count, quiz_indices=indices)
        with pytest.raises(ValidationError, match="8 sampai 10"):
            StudyPackage.model_validate(payload)


class TestLLMOrchestration:
    def test_clean_json_text_strips_code_fence(self) -> None:
        fenced = '```json\n{"a": 1}\n```'
        assert clean_json_text(fenced) == '{"a": 1}'

    def test_split_markdown_by_slides_preserves_slide_boundaries(self) -> None:
        slides = [
            f"## Slide {i}\n\n" + ("Isi materi penting tentang farmasi. " * 20)
            for i in range(1, 11)
        ]
        md = "# Ekstraksi Materi: test.pptx\n\n---\n\n" + "\n\n---\n\n".join(slides)
        chunks = split_markdown_by_slides(md, max_chars_per_chunk=2200)
        assert len(chunks) >= 3
        for chunk in chunks:
            assert "## Slide " in chunk

    def test_primary_call_succeeds_and_saves_result_json(self, tmp_path: Path) -> None:
        valid_json = json.dumps(_make_valid_payload())
        calls: list[type] = []

        def fake_gen(prompt: str, schema_cls: type) -> str:
            calls.append(schema_cls)
            return valid_json

        client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.8-flash",
            raw_generator=fake_gen,
        )
        pkg = client.generate_study_package("## Slide 1\nMateri uji", course_name="Farmasi")
        assert calls == [StudyPackage]

        out = save_study_package(pkg, tmp_path / "result.json")
        assert out.exists()
        reloaded = StudyPackage.model_validate_json(out.read_text(encoding="utf-8"))
        assert reloaded.judul_materi == pkg.judul_materi

    def test_validation_retry_recovers_on_second_attempt(self) -> None:
        valid_json = json.dumps(_make_valid_payload())
        prompts_seen: list[str] = []

        def fake_gen(prompt: str, schema_cls: type) -> str:
            prompts_seen.append(prompt)
            if len(prompts_seen) == 1:
                return "{invalid truncated json"
            return valid_json

        client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.8-flash",
            raw_generator=fake_gen,
        )
        pkg = client.generate_study_package("## Slide 1\nMateri uji")
        assert len(prompts_seen) == 2
        assert "CATATAN PERBAIKAN" in prompts_seen[1]
        assert len(pkg.quiz) == 8

    def test_split_fallback_runs_after_primary_validation_retries_exhausted(self) -> None:
        full_payload = _make_valid_payload()
        summary_json = json.dumps(
            {
                "judul_materi": full_payload["judul_materi"],
                "ringkasan": full_payload["ringkasan"],
                "glosarium": full_payload["glosarium"],
            }
        )
        practice_json = json.dumps(
            {
                "flashcard": full_payload["flashcard"],
                "quiz": full_payload["quiz"],
            }
        )
        schemas_called: list[type] = []

        def fake_gen(prompt: str, schema_cls: type) -> str:
            schemas_called.append(schema_cls)
            if schema_cls is StudyPackage:
                return '{"truncated": true'
            if schema_cls is SummaryPart:
                return summary_json
            if schema_cls is PracticePart:
                return practice_json
            raise AssertionError(f"Unexpected schema: {schema_cls}")

        client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.8-flash",
            validation_retries=2,
            raw_generator=fake_gen,
        )
        pkg = client.generate_study_package("## Slide 1\nMateri uji")
        assert schemas_called == [
            StudyPackage,
            StudyPackage,
            StudyPackage,
            SummaryPart,
            PracticePart,
        ]
        assert len(pkg.flashcard) == 16

    def test_rate_limit_retries_with_exponential_backoff_then_raises_quota_error(
        self,
    ) -> None:
        class FakeRateLimitError(Exception):
            code = 429

        sleep_calls: list[float] = []

        def fake_gen(prompt: str, schema_cls: type) -> str:
            raise FakeRateLimitError("429 RESOURCE_EXHAUSTED: quota exceeded")

        client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.8-flash",
            rate_limit_retries=3,
            initial_backoff_seconds=2.0,
            sleep_fn=sleep_calls.append,
            raw_generator=fake_gen,
        )

        with pytest.raises(LLMQuotaError, match="Kuota gratis Gemini"):
            client.generate_study_package("## Slide 1\nMateri uji")

        assert sleep_calls == [2.0, 4.0, 8.0]

    def test_long_material_triggers_slide_chunking_and_merges(self) -> None:
        full_payload = _make_valid_payload()
        digest_json = json.dumps(
            {
                "bagian": full_payload["ringkasan"]["bagian"],
                "glosarium": full_payload["glosarium"],
            }
        )
        full_json = json.dumps(full_payload)
        schemas_called: list[type] = []

        def fake_gen(prompt: str, schema_cls: type) -> str:
            schemas_called.append(schema_cls)
            if schema_cls is ChunkDigest:
                return digest_json
            return full_json

        slides = [
            f"## Slide {i}\n\n" + ("Konten kuliah sangat panjang. " * 25)
            for i in range(1, 9)
        ]
        long_md = "# Ekstraksi Materi: panjang.pptx\n\n---\n\n" + "\n\n---\n\n".join(slides)

        client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.8-flash",
            max_single_call_chars=1500,
            max_chunk_chars=1500,
            raw_generator=fake_gen,
        )
        pkg = client.generate_study_package(long_md, course_name="Farmasi Bencana")

        assert schemas_called.count(ChunkDigest) >= 2
        assert schemas_called[-1] is StudyPackage
        assert len(pkg.quiz) == 8
