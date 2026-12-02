"""Unit tests for Phase 4: HTML summary, PDF (Edge headless), and HTML flashcards."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.render_flashcards import render_flashcards_html
from app.render_html import render_summary_html
from app.render_pdf import (
    PDFRenderError,
    find_browser_executable,
    render_html_file_to_pdf,
    render_summary_pdf,
)
from app.schemas import StudyPackage


def _sample_package(*, with_special_chars: bool = True) -> StudyPackage:
    special = " (±5°C → 10 μm, “aman” & <script>alert(1)</script>)" if with_special_chars else ""
    return StudyPackage.model_validate(
        {
            "judul_materi": f"Pengelolaan Obat Bencana{special}",
            "ringkasan": {
                "gambaran_umum": (
                    "Ringkasan ini membahas kesiapsiagaan, tanggap darurat, dan pemulihan "
                    "logistik farmasi di daerah bencana."
                ),
                "bagian": [
                    {
                        "judul": "Penyimpanan & Cold Chain",
                        "poin_penting": [
                            "Terapkan metode FEFO (First Expired, First Out).",
                            "Jaga suhu vaksin 2–8°C sepanjang rantai dingin.",
                        ],
                        "penjelasan": (
                            "Stabilitas suhu dan rotasi stok yang benar mencegah kerusakan "
                            "vaksin maupun obat esensial di lapangan."
                        ),
                    },
                    {
                        "judul": "Donasi Obat Internasional",
                        "poin_penting": [
                            "Masa kedaluwarsa minimal 2 tahun saat diterima.",
                            "Berat karton tidak lebih dari 50 kg.",
                        ],
                        "penjelasan": (
                            "Pedoman WHO memastikan obat donasi bermanfaat bagi penerima "
                            "tanpa menimbulkan penumpukan limbah medis."
                        ),
                    },
                ],
                "kesimpulan": (
                    "Manajemen logistik yang tertib menjaga mutu dan ketersediaan obat "
                    "pada seluruh fase bencana."
                ),
            },
            "glosarium": [
                {"istilah": "FEFO", "arti": "First Expired, First Out."},
                {"istilah": "RHA", "arti": "Rapid Health Assessment."},
            ],
            "flashcard": [
                {
                    "pertanyaan": f"Pertanyaan kartu {i}: apa arti konsep ke-{i}? </script>",
                    "jawaban": f"Jawaban ringkas kartu {i} (±{i} menit).",
                }
                for i in range(1, 16)
            ],
            "quiz": [
                {
                    "pertanyaan": f"Studi kasus soal kuis ke-{i + 1}: tindakan paling tepat?",
                    "opsi": [f"Pilihan A{i}", f"Pilihan B{i}", f"Pilihan C{i}", f"Pilihan D{i}", f"Pilihan E{i}"],
                    "index_benar": i % 5,
                    "penjelasan": f"Penjelasan soal {i + 1}.",
                }
                for i in range(8)
            ],
        }
    )


class TestSummaryHTMLRenderer:
    def test_render_summary_html_self_contained_and_escaped(self, tmp_path: Path) -> None:
        pkg = _sample_package(with_special_chars=True)
        out_html = tmp_path / "summary.html"

        html_text = render_summary_html(
            pkg,
            course_name="Farmasi Bencana",
            source_filename="Bencana_2026.pptx",
            low_text_slides=[2, 3, 4],
            generated_at="01/12/2026 15:00",
            output_path=out_html,
        )

        assert out_html.exists()
        assert out_html.read_text(encoding="utf-8") == html_text

        # Self-contained: no external CDN links
        assert "http://" not in html_text
        assert "https://" not in html_text
        assert "<style>" in html_text
        assert "@media print" in html_text
        assert "size: A4" in html_text

        # Content & escaping
        assert "Farmasi Bencana" in html_text
        assert "Penyimpanan &amp; Cold Chain" in html_text
        assert "Slide 2, 3, 4" in html_text
        assert "<script>alert(1)</script>" not in html_text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
        assert "±5°C → 10 μm" in html_text


class TestFlashcardsHTMLRenderer:
    def test_render_flashcards_html_features_and_script_safety(
        self, tmp_path: Path
    ) -> None:
        pkg = _sample_package(with_special_chars=True)
        out_html = tmp_path / "flashcards.html"

        html_text = render_flashcards_html(
            pkg,
            course_name="Farmasi Bencana",
            output_path=out_html,
        )

        assert out_html.exists()
        assert "http://" not in html_text
        assert "https://" not in html_text

        # Required FR-15 interactive controls & persistence
        assert "localStorage" in html_text
        assert "is-flipped" in html_text
        assert 'event.code === "Space"' in html_text
        assert 'event.key === "ArrowRight"' in html_text
        assert 'event.key === "ArrowLeft"' in html_text
        assert "Acak Kartu" in html_text
        assert "Sudah Hafal" in html_text
        assert "progress-fill" in html_text

        # Script-closing tag inside card text must be escaped safely
        assert "</script>" in html_text  # only the real closing tag
        assert html_text.count("</script>") == 1
        assert "<\\/script>" in html_text


class TestPDFRenderer:
    def test_find_browser_executable_locates_edge_or_chrome(self) -> None:
        browser = find_browser_executable()
        assert browser.exists()
        assert browser.suffix.lower() == ".exe"

    def test_render_summary_pdf_produces_valid_pdf_with_indonesian_chars(
        self, tmp_path: Path
    ) -> None:
        pkg = _sample_package(with_special_chars=True)
        out_pdf = tmp_path / "ringkasan.pdf"

        result_path = render_summary_pdf(
            pkg,
            out_pdf,
            course_name="Farmasi Bencana",
            source_filename="Bencana_2026.pptx",
            low_text_slides=[2, 3, 4],
        )

        assert result_path == out_pdf.resolve()
        assert out_pdf.exists()
        pdf_bytes = out_pdf.read_bytes()
        assert pdf_bytes.startswith(b"%PDF-")
        assert len(pdf_bytes) > 5_000

    def test_render_html_file_to_pdf_missing_source_raises(self, tmp_path: Path) -> None:
        with pytest.raises(PDFRenderError, match="tidak ditemukan"):
            render_html_file_to_pdf(tmp_path / "missing.html", tmp_path / "out.pdf")
