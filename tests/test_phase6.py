"""Unit tests for Phase 6: resilience, error handling, /riwayat, job TTL, and run_bot.bat."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pptx import Presentation
from telegram.error import NetworkError, TimedOut

from app import auth
from app.config import BASE_DIR
from app.handlers import format_callback_handler, prune_expired_jobs, riwayat_command
from app.llm import GeminiStudyClient
from app.pipeline import PendingJob, StudyPipeline
from app.pptx_extract import PPTXExtractionError
from app.render_pdf import PDFRenderError
from app.storage import MaterialStorage


def _make_image_only_pptx(path: Path) -> Path:
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6])
    prs.slides.add_slide(prs.slide_layouts[6])
    prs.save(str(path))
    return path


class TestResilience:
    def test_all_empty_slides_rejected_before_llm_and_cleans_up_folder(
        self, tmp_path: Path
    ) -> None:
        empty_deck = _make_image_only_pptx(tmp_path / "scan_only.pptx")
        llm_called = False

        def should_not_be_called(_p: str, _s: type) -> str:
            nonlocal llm_called
            llm_called = True
            return "{}"

        storage = MaterialStorage(tmp_path / "data")
        pipeline = StudyPipeline(
            storage=storage,
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=should_not_be_called,
            ),
        )
        bot = SimpleNamespace(
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )

        async def copy_download(dest: Path) -> None:
            shutil.copyfile(empty_deck, dest)

        with pytest.raises(PPTXExtractionError, match="hampir tidak memiliki teks"):
            asyncio.run(
                pipeline.process(
                    bot=bot,
                    chat_id=1,
                    user_id=1,
                    course_name="Farmasi",
                    original_filename="scan_only.pptx",
                    output_format="html",
                    download_fn=copy_download,
                )
            )

        assert llm_called is False
        # Incomplete session folder should be removed cleanly.
        assert list((tmp_path / "data" / "Farmasi").iterdir()) == []

    def test_download_failure_cleans_up_session_folder(self, tmp_path: Path) -> None:
        storage = MaterialStorage(tmp_path / "data")
        pipeline = StudyPipeline(
            storage=storage,
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=lambda _p, _s: "{}",
            ),
        )
        bot = SimpleNamespace()

        async def broken_download(_dest: Path) -> None:
            raise NetworkError("connection dropped")

        with pytest.raises(NetworkError):
            asyncio.run(
                pipeline.process(
                    bot=bot,
                    chat_id=1,
                    user_id=1,
                    course_name="Farmasi",
                    original_filename="materi.pptx",
                    output_format="html",
                    download_fn=broken_download,
                )
            )

        assert list((tmp_path / "data" / "Farmasi").iterdir()) == []

    @pytest.mark.parametrize(
        ("exc_to_raise", "expected_snippet"),
        [
            (TimedOut("request timeout"), "habis waktu (timeout)"),
            (NetworkError("socket closed"), "Koneksi jaringan terputus"),
            (PDFRenderError("Edge gagal"), "Gagal membuat file PDF"),
            (PPTXExtractionError("File rusak"), "Gagal membaca file PowerPoint"),
            (RuntimeError("boom"), "kendala teknis"),
        ],
    )
    def test_callback_handler_maps_errors_to_friendly_indonesian_messages(
        self, exc_to_raise: Exception, expected_snippet: str
    ) -> None:
        auth.configure_allowed_users([111111])
        fake_pipeline = SimpleNamespace(
            is_busy=False,
            process=AsyncMock(side_effect=exc_to_raise),
        )
        job = PendingJob(
            job_id="errjob1234",
            user_id=111111,
            chat_id=111111,
            file_id="f1",
            file_name="test.pptx",
            file_size=100,
            course_name="Umum",
            created_at=datetime.now(),
        )
        ctx = SimpleNamespace(
            bot=SimpleNamespace(),
            bot_data={"pipeline": fake_pipeline, "pending_jobs": {job.job_id: job}},
        )
        query = SimpleNamespace(
            data="fmt:errjob1234:pdf",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=query,
        )

        asyncio.run(format_callback_handler(update, ctx))

        query.edit_message_text.assert_awaited()
        last_msg = query.edit_message_text.await_args_list[-1].args[0]
        assert expected_snippet in last_msg

    def test_callback_handler_does_not_crash_if_status_edit_fails_on_network_drop(
        self,
    ) -> None:
        auth.configure_allowed_users([111111])
        fake_pipeline = SimpleNamespace(
            is_busy=False,
            process=AsyncMock(side_effect=NetworkError("offline")),
        )
        job = PendingJob(
            job_id="drop123456",
            user_id=111111,
            chat_id=111111,
            file_id="f1",
            file_name="test.pptx",
            file_size=100,
            course_name="Umum",
            created_at=datetime.now(),
        )
        ctx = SimpleNamespace(
            bot=SimpleNamespace(),
            bot_data={"pipeline": fake_pipeline, "pending_jobs": {job.job_id: job}},
        )
        query = SimpleNamespace(
            data="fmt:drop123456:html",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(side_effect=NetworkError("still offline")),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=query,
        )

        # Must complete cleanly without propagating NetworkError.
        asyncio.run(format_callback_handler(update, ctx))

    def test_prune_expired_jobs_removes_only_stale_entries(self) -> None:
        now = datetime(2026, 12, 2, 12, 0)
        old_job = PendingJob(
            job_id="old",
            user_id=1,
            chat_id=1,
            file_id="f1",
            file_name="a.pptx",
            file_size=10,
            course_name="Umum",
            created_at=now - timedelta(minutes=45),
        )
        fresh_job = PendingJob(
            job_id="fresh",
            user_id=1,
            chat_id=1,
            file_id="f2",
            file_name="b.pptx",
            file_size=10,
            course_name="Umum",
            created_at=now - timedelta(minutes=5),
        )
        jobs = {"old": old_job, "fresh": fresh_job}

        removed = prune_expired_jobs(jobs, max_age_minutes=30, now=now)
        assert removed == 1
        assert "old" not in jobs
        assert "fresh" in jobs


class TestHistoryCommand:
    def test_riwayat_blocked_for_unauthorized_user(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=999999),
            effective_message=SimpleNamespace(reply_text=reply_mock),
        )
        ctx = SimpleNamespace(bot_data={"storage": MaterialStorage(tmp_path / "data")})

        asyncio.run(riwayat_command(update, ctx))
        reply_mock.assert_awaited_once_with(auth.UNAUTHORIZED_MESSAGE)

    def test_riwayat_empty_state(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(reply_text=reply_mock),
        )
        ctx = SimpleNamespace(bot_data={"storage": MaterialStorage(tmp_path / "data")})

        asyncio.run(riwayat_command(update, ctx))
        reply_mock.assert_awaited_once()
        assert "Belum ada riwayat materi" in reply_mock.await_args.args[0]

    def test_riwayat_lists_latest_10_and_tolerates_corrupt_json(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        data_dir = tmp_path / "data"
        storage = MaterialStorage(data_dir)

        # Create 12 saved materials + 1 ignored _tmp folder + 1 corrupt result.json
        base_ts = 1_760_000_000
        for i in range(1, 13):
            folder = data_dir / "Farmasi" / f"20261202-10{i:02d}_Materi_{i}"
            folder.mkdir(parents=True)
            result_file = folder / "result.json"
            if i == 11:
                result_file.write_text("{broken json", encoding="utf-8")
            else:
                result_file.write_text(
                    json.dumps(
                        {
                            "judul_materi": f"Judul Kuliah Ke-{i}",
                            "flashcard": [{}] * 15,
                            "quiz": [{}] * 8,
                        }
                    ),
                    encoding="utf-8",
                )
            (folder / f"Farmasi_Materi_{i}_ringkasan.html").write_text("<html/>", encoding="utf-8")
            if i % 2 == 0:
                (folder / f"Farmasi_Materi_{i}_ringkasan.pdf").write_bytes(b"%PDF-1.4")
            mtime = base_ts + i * 60
            os.utime(result_file, (mtime, mtime))
            os.utime(folder, (mtime, mtime))

        tmp_folder = data_dir / "_tmp" / "20261202-1200_ignore_me"
        tmp_folder.mkdir(parents=True)
        (tmp_folder / "result.json").write_text('{"judul_materi":"IGNORED"}', encoding="utf-8")

        reply_mock = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(reply_text=reply_mock),
        )
        ctx = SimpleNamespace(bot_data={"storage": storage})

        asyncio.run(riwayat_command(update, ctx))

        reply_mock.assert_awaited_once()
        text = reply_mock.await_args.args[0]
        assert "Riwayat 10 Materi Terakhir" in text
        assert "Judul Kuliah Ke-12" in text
        assert "HTML/PDF" in text
        assert "Materi 11" in text  # fallback name when result.json is corrupt
        assert "Judul Kuliah Ke-1<" not in text
        assert "IGNORED" not in text


class TestRunBotBat:
    def test_run_bot_bat_exists_and_has_auto_restart_loop(self) -> None:
        bat_path = BASE_DIR / "run_bot.bat"
        assert bat_path.exists()
        content = bat_path.read_text(encoding="utf-8")
        assert "venv\\Scripts\\python.exe" in content
        assert "-m app.main" in content
        assert ":loop" in content
        assert "goto :loop" in content
        assert "chcp 65001" in content

    def test_setup_bat_exists_and_installs_requirements(self) -> None:
        bat_path = BASE_DIR / "setup.bat"
        assert bat_path.exists()
        content = bat_path.read_text(encoding="utf-8")
        assert "python -m venv venv" in content
        assert "pip install -r requirements.txt" in content
        assert ".env.example" in content
        assert "chcp 65001" in content
