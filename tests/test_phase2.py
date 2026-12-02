"""Unit tests for Phase 2: PPTX extraction and document upload handler."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pptx import Presentation

from app import auth
from app.config import load_settings
from app.handlers import (
    MAX_TELEGRAM_DOWNLOAD_BYTES,
    document_handler,
    validate_upload,
)
from app.pptx_extract import (
    LOW_TEXT_MARKER,
    PPTXExtractionError,
    extract_pptx,
    sanitize_name,
)
from tests.fixtures.generate_sample import create_sample_pptx


class TestPPTXExtraction:
    def test_extract_sample_pptx_complete(self, tmp_path: Path) -> None:
        pptx_file = create_sample_pptx(tmp_path / "sample_lecture.pptx")
        md_out = tmp_path / "extracted.md"

        result = extract_pptx(pptx_file, output_md_path=md_out)

        assert result.total_slides == 5
        assert [s.number for s in result.slides] == [1, 2, 3, 4, 5]

        # Slide 1: title, bullets, notes (title not duplicated in texts)
        s1 = result.slides[0]
        assert s1.title == "Pengantar Sistem Kendali PID"
        assert s1.title not in s1.texts
        assert any("Proportional (P)" in line for line in s1.texts)
        assert "tuning PID" in s1.notes
        assert s1.is_low_text is False

        # Slide 2: table + notes
        s2 = result.slides[1]
        assert s2.title == "Pengaruh Parameter PID"
        assert len(s2.tables) == 1
        assert s2.tables[0][0] == ("Parameter", "Rise Time", "Steady-State Error")
        assert s2.tables[0][2] == ("Ki naik", "Menurun", "Hilang")
        assert "UTS" in s2.notes
        assert s2.is_low_text is False

        # Slide 3: grouped shapes + nested grouped shape
        s3 = result.slides[2]
        assert s3.title == "Blok Diagram Sensor dan Aktuator"
        joined_s3 = "\n".join(s3.texts)
        assert "Sensor Suhu Thermocouple" in joined_s3
        assert "Mikrokontroler STM32" in joined_s3
        assert "Aktuator Pemanas PWM" in joined_s3
        assert s3.is_low_text is False

        # Slide 4: empty slide -> low text
        s4 = result.slides[3]
        assert s4.is_low_text is True

        # Slide 5: title + image only -> low text
        s5 = result.slides[4]
        assert s5.has_visual is True
        assert s5.is_low_text is True

        assert result.low_text_slide_numbers == [4, 5]
        assert result.low_text_count == 2

        # Verify extracted.md on disk
        assert md_out.exists()
        md_text = md_out.read_text(encoding="utf-8")
        assert "# Ekstraksi Materi: sample_lecture.pptx" in md_text
        assert "- Total slide: 5" in md_text
        assert "| Parameter | Rise Time | Steady-State Error |" in md_text
        assert "### Catatan Pembicara" in md_text
        assert md_text.count(LOW_TEXT_MARKER) == 2

    def test_extract_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(PPTXExtractionError, match="tidak ditemukan"):
            extract_pptx(tmp_path / "nope.pptx")

    def test_extract_wrong_extension_raises(self, tmp_path: Path) -> None:
        ppt_file = tmp_path / "old.ppt"
        ppt_file.write_bytes(b"not a pptx")
        with pytest.raises(PPTXExtractionError, match=r"\.pptx"):
            extract_pptx(ppt_file)

    def test_extract_corrupt_pptx_raises(self, tmp_path: Path) -> None:
        bad_file = tmp_path / "broken.pptx"
        bad_file.write_bytes(b"this is definitely not a valid zip archive")
        with pytest.raises(PPTXExtractionError, match="rusak"):
            extract_pptx(bad_file)

    def test_extract_zero_slides_raises(self, tmp_path: Path) -> None:
        empty_pptx = tmp_path / "zero.pptx"
        Presentation().save(str(empty_pptx))
        with pytest.raises(PPTXExtractionError, match="tidak memiliki slide"):
            extract_pptx(empty_pptx)

    def test_sanitize_name_removes_windows_forbidden_chars(self) -> None:
        assert sanitize_name('Bab 1: Sistem <PID> / "Kontrol"?*') == "Bab_1_Sistem_PID_Kontrol"
        assert sanitize_name("   ...   ", fallback="Umum") == "Umum"


class TestUploadValidation:
    def test_valid_pptx_returns_none(self) -> None:
        assert validate_upload("Kuliah_01.pptx", 1024 * 500) is None
        assert validate_upload("KULIAH.PPTX", MAX_TELEGRAM_DOWNLOAD_BYTES) is None

    def test_old_ppt_rejected_with_clear_instruction(self) -> None:
        msg = validate_upload("materi_lama.ppt", 1024)
        assert msg is not None
        assert ".ppt" in msg
        assert ".pptx" in msg

    @pytest.mark.parametrize("filename", ["modul.pdf", "catatan.docx", "gambar.png", "noext"])
    def test_non_pptx_extensions_rejected(self, filename: str) -> None:
        msg = validate_upload(filename, 1024)
        assert msg is not None
        assert ".pptx" in msg

    def test_oversized_file_rejected(self) -> None:
        msg = validate_upload("gede.pptx", MAX_TELEGRAM_DOWNLOAD_BYTES + 1)
        assert msg is not None
        assert "20 MB" in msg


class TestDocumentHandler:
    def _make_context(self, tmp_path: Path) -> SimpleNamespace:
        settings = load_settings(
            {
                "TELEGRAM_BOT_TOKEN": "dummy-token",
                "ALLOWED_USER_IDS": "111111",
                "GEMINI_API_KEY": "dummy-key",
                "GEMINI_MODEL": "gemini-3.8-flash",
                "DATA_DIR": str(tmp_path / "data"),
            }
        )
        return SimpleNamespace(bot_data={"settings": settings})

    def test_document_handler_blocks_unauthorized_user(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=999999),
            effective_message=SimpleNamespace(
                document=SimpleNamespace(file_name="a.pptx", file_size=100),
                caption="Mekatronika",
                reply_text=reply_mock,
            ),
        )
        asyncio.run(document_handler(update, self._make_context(tmp_path)))
        reply_mock.assert_awaited_once_with(auth.UNAUTHORIZED_MESSAGE)

    def test_document_handler_rejects_ppt_file(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(
                document=SimpleNamespace(file_name="dosen.ppt", file_size=500),
                caption="",
                reply_text=reply_mock,
            ),
        )
        asyncio.run(document_handler(update, self._make_context(tmp_path)))
        reply_mock.assert_awaited_once()
        assert ".pptx" in reply_mock.await_args.args[0]

    def test_document_handler_accepts_valid_pptx_and_shows_format_buttons(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        document = SimpleNamespace(
            file_id="file-123",
            file_name="Pertemuan 03 - PID.pptx",
            file_size=12345,
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(
                chat_id=111111,
                document=document,
                caption="Sistem Kendali",
                reply_text=reply_mock,
            ),
        )

        ctx = self._make_context(tmp_path)
        asyncio.run(document_handler(update, ctx))

        reply_mock.assert_awaited_once()
        reply_text = reply_mock.await_args.args[0]
        reply_markup = reply_mock.await_args.kwargs["reply_markup"]
        assert "Mau ringkasan dalam format apa?" in reply_text
        assert "Sistem Kendali" in reply_text
        button_labels = [btn.text for btn in reply_markup.inline_keyboard[0]]
        assert button_labels == ["HTML", "PDF", "Keduanya"]
        assert len(ctx.bot_data["pending_jobs"]) == 1

    def test_document_handler_rejects_oversized_pptx(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        document = SimpleNamespace(
            file_id="file-big",
            file_name="gede.pptx",
            file_size=MAX_TELEGRAM_DOWNLOAD_BYTES + 100,
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(
                chat_id=111111,
                document=document,
                caption="",
                reply_text=reply_mock,
            ),
        )

        asyncio.run(document_handler(update, self._make_context(tmp_path)))

        reply_mock.assert_awaited_once()
        assert "20 MB" in reply_mock.await_args.args[0]
