"""Unit tests for Phase 5: storage, delivery, end-to-end pipeline, lock, and callbacks."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Poll
from telegram.error import TelegramError

from app import auth
from app.delivery import (
    TELEGRAM_POLL_EXPLANATION_MAX,
    TELEGRAM_POLL_OPTION_MAX,
    TELEGRAM_POLL_QUESTION_MAX,
    deliver_study_package,
    prepare_quiz_poll,
    truncate_clean,
)
from app.handlers import document_handler, format_callback_handler
from app.llm import GeminiStudyClient, LLMQuotaError
from app.pipeline import (
    PendingJob,
    PipelineBusyError,
    StudyPipeline,
    format_completion_message,
)
from app.schemas import QuizItem, StudyPackage
from app.storage import MaterialStorage
from tests.fixtures.generate_sample import create_sample_pptx


def _make_sample_package_json() -> str:
    payload = {
        "judul_materi": "Sistem Kendali PID Dasar",
        "ringkasan": {
            "gambaran_umum": (
                "Materi ini membahas komponen Proportional, Integral, dan Derivative "
                "dalam sistem kendali otomatis beserta perannya."
            ),
            "bagian": [
                {
                    "judul": "Komponen PID",
                    "poin_penting": [
                        "P merespons error saat ini.",
                        "I menghilangkan steady-state error.",
                        "D meredam overshoot.",
                    ],
                    "penjelasan": (
                        "Kombinasi tiga parameter PID menjaga kestabilan dan ketepatan respon sistem."
                    ),
                }
            ],
            "kesimpulan": "Tuning parameter Kp, Ki, dan Kd menentukan kinerja kendali PID.",
        },
        "glosarium": [
            {"istilah": "PID", "arti": "Proportional-Integral-Derivative controller."},
            {"istilah": "PWM", "arti": "Pulse Width Modulation."},
        ],
        "flashcard": [
            {
                "pertanyaan": f"Pertanyaan flashcard ke-{i} tentang PID?",
                "jawaban": f"Jawaban ringkas kartu ke-{i}.",
            }
            for i in range(1, 16)
        ],
        "quiz": [
            {
                "pertanyaan": f"Kasus lapangan nomor {i + 1}: sistem kontrol PID mengalami osilasi. Tindakan paling tepat?",
                "opsi": [
                    f"Opsi jawaban A untuk soal {i + 1}",
                    f"Opsi jawaban B untuk soal {i + 1}",
                    f"Opsi jawaban C untuk soal {i + 1}",
                    f"Opsi jawaban D untuk soal {i + 1}",
                    f"Opsi jawaban E untuk soal {i + 1}",
                ],
                "index_benar": i % 5,
                "penjelasan": f"Penjelasan singkat soal nomor {i + 1}.",
            }
            for i in range(10)
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


class TestMaterialStorage:
    def test_create_session_paths_single_owner_sanitized_and_unique(
        self, tmp_path: Path
    ) -> None:
        storage = MaterialStorage(tmp_path / "data", per_user_dir=False)
        fixed_now = datetime(2026, 12, 2, 10, 30)

        p1 = storage.create_session_paths(
            course_name='Mekatronika: <Dasar> / "A"',
            original_filename="Pertemuan 01 - PID?.pptx",
            user_id=123456789,
            now=fixed_now,
        )
        p2 = storage.create_session_paths(
            course_name='Mekatronika: <Dasar> / "A"',
            original_filename="Pertemuan 01 - PID?.pptx",
            user_id=123456789,
            now=fixed_now,
        )

        assert p1.folder.exists()
        assert p1.folder.parent.name == "Mekatronika_Dasar_A"
        assert p1.folder.name == "20261202-1030_Pertemuan_01_-_PID"
        assert p2.folder.name == "20261202-1030_Pertemuan_01_-_PID_2"
        assert p1.summary_html.name.endswith("_ringkasan.html")
        assert p1.summary_pdf.name.endswith("_ringkasan.pdf")
        assert p1.flashcards_html.name.endswith("_flashcard.html")
        assert p1.extracted_md.name == "extracted.md"
        assert p1.result_json.name == "result.json"

    def test_create_session_paths_optional_per_user_mode(self, tmp_path: Path) -> None:
        storage = MaterialStorage(tmp_path / "data", per_user_dir=True)
        paths = storage.create_session_paths(
            course_name="Farmasi",
            original_filename="Bab1.pptx",
            user_id=999,
            now=datetime(2026, 12, 2, 11, 0),
        )
        assert paths.folder.parent.parent.name == "999"
        assert paths.folder.parent.name == "Farmasi"


class TestDelivery:
    def test_prepare_quiz_poll_labels_a_to_e_truncates_and_keeps_unique(self) -> None:
        long_prefix = "Pilihan tindakan klinis " + ("panjang " * 12)
        item = QuizItem(
            pertanyaan="Kasus klinis " + ("panjang " * 60),
            opsi=[
                "A. " + long_prefix + "satu",
                long_prefix + "dua",
                long_prefix + "tiga",
                long_prefix + "empat",
                long_prefix + "lima",
            ],
            index_benar=4,
            penjelasan="Baris satu\n\nBaris dua\nBaris tiga " + ("detail " * 40),
        )

        prepared = prepare_quiz_poll(item)
        assert len(prepared.question) <= TELEGRAM_POLL_QUESTION_MAX
        assert len(prepared.explanation) <= TELEGRAM_POLL_EXPLANATION_MAX
        assert "\n" not in prepared.explanation
        assert len(prepared.options) == 5
        assert prepared.options[0].startswith("A. ")
        assert not prepared.options[0].startswith("A. A. ")
        assert prepared.options[1].startswith("B. ")
        assert prepared.options[2].startswith("C. ")
        assert prepared.options[3].startswith("D. ")
        assert prepared.options[4].startswith("E. ")
        assert all(len(opt) <= TELEGRAM_POLL_OPTION_MAX for opt in prepared.options)
        assert len(set(opt.casefold() for opt in prepared.options)) == 5
        assert prepared.correct_option_id == 4

    def test_truncate_clean_preserves_short_text(self) -> None:
        assert truncate_clean("Halo dunia", 50) == "Halo dunia"

    def test_deliver_study_package_sends_docs_and_polls_with_delay(
        self, tmp_path: Path
    ) -> None:
        pkg = StudyPackage.model_validate_json(_make_sample_package_json())
        doc1 = tmp_path / "ringkasan.html"
        doc2 = tmp_path / "flashcard.html"
        doc1.write_text("<html>ringkasan</html>", encoding="utf-8")
        doc2.write_text("<html>flashcard</html>", encoding="utf-8")

        bot = SimpleNamespace(
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )
        delays: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            delays.append(seconds)

        report = asyncio.run(
            deliver_study_package(
                bot=bot,
                chat_id=12345,
                package=pkg,
                documents=[(doc1, "Ringkasan"), (doc2, "Flashcard")],
                max_quiz_polls=5,
                poll_delay_seconds=1.0,
                sleep_fn=fake_sleep,
            )
        )

        assert report.documents_sent == 2
        assert report.polls_sent == 5
        assert report.poll_errors == 0
        assert bot.send_document.await_count == 2
        assert bot.send_poll.await_count == 5
        assert delays == [1.0, 1.0, 1.0, 1.0]

        first_poll_kwargs = bot.send_poll.await_args_list[0].kwargs
        assert first_poll_kwargs["type"] == Poll.QUIZ
        assert first_poll_kwargs["correct_option_id"] == 0

    def test_deliver_continues_when_single_poll_fails(self, tmp_path: Path) -> None:
        pkg = StudyPackage.model_validate_json(_make_sample_package_json())
        call_count = 0

        async def flaky_poll(**_kwargs) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise TelegramError("transient poll error")

        bot = SimpleNamespace(
            send_document=AsyncMock(),
            send_poll=AsyncMock(side_effect=flaky_poll),
            send_message=AsyncMock(),
        )

        async def no_sleep(_seconds: float) -> None:
            return None

        report = asyncio.run(
            deliver_study_package(
                bot=bot,
                chat_id=12345,
                package=pkg,
                documents=[],
                max_quiz_polls=3,
                poll_delay_seconds=0.0,
                sleep_fn=no_sleep,
            )
        )
        assert report.polls_sent == 2
        assert report.poll_errors == 1


class TestStudyPipeline:
    @pytest.mark.parametrize("chosen_format", ["html", "pdf", "both"])
    def test_end_to_end_pipeline_formats_and_local_storage(
        self, tmp_path: Path, chosen_format: str
    ) -> None:
        source_pptx = create_sample_pptx(tmp_path / "source.pptx")
        storage = MaterialStorage(tmp_path / "data")
        llm_client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.5-flash-lite",
            raw_generator=lambda _p, _s: _make_sample_package_json(),
        )
        pipeline = StudyPipeline(
            storage=storage,
            llm_client=llm_client,
            max_quiz_polls=4,
            poll_delay_seconds=0.0,
        )

        bot = SimpleNamespace(
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )
        statuses: list[str] = []

        async def on_status(msg: str) -> None:
            statuses.append(msg)

        async def fake_download(dest: Path) -> None:
            shutil.copyfile(source_pptx, dest)

        result = asyncio.run(
            pipeline.process(
                bot=bot,
                chat_id=123456789,
                user_id=123456789,
                course_name="Mekatronika",
                original_filename="Kuliah_PID.pptx",
                output_format=chosen_format,  # type: ignore[arg-type]
                download_fn=fake_download,
                status_callback=on_status,
            )
        )

        # Status progression across all 4 stages
        assert len(statuses) == 4
        assert "(1/4)" in statuses[0]
        assert "(2/4)" in statuses[1]
        assert "(3/4)" in statuses[2]
        assert "(4/4)" in statuses[3]

        # Local files saved cleanly
        assert result.paths.original_pptx.exists()
        assert result.paths.extracted_md.exists()
        assert result.paths.result_json.exists()
        assert result.paths.flashcards_html.exists()

        if chosen_format == "html":
            assert result.paths.summary_html.exists()
            assert not result.paths.summary_pdf.exists()
            assert result.delivery.documents_sent == 2
        elif chosen_format == "pdf":
            assert not result.paths.summary_html.exists()
            assert result.paths.summary_pdf.exists()
            assert result.paths.summary_pdf.read_bytes().startswith(b"%PDF-")
            assert result.delivery.documents_sent == 2
        else:
            assert result.paths.summary_html.exists()
            assert result.paths.summary_pdf.exists()
            assert result.delivery.documents_sent == 3

        assert result.delivery.polls_sent == 4
        completion = format_completion_message(result, base_dir=tmp_path)
        assert "Slide 4, 5" in completion
        assert "Mekatronika" in completion

    def test_pipeline_single_process_lock_rejects_concurrent_run(
        self, tmp_path: Path
    ) -> None:
        source_pptx = create_sample_pptx(tmp_path / "source.pptx")
        storage = MaterialStorage(tmp_path / "data")
        llm_client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.5-flash-lite",
            raw_generator=lambda _p, _s: _make_sample_package_json(),
        )
        pipeline = StudyPipeline(
            storage=storage,
            llm_client=llm_client,
            max_quiz_polls=2,
            poll_delay_seconds=0.0,
        )
        bot = SimpleNamespace(
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )

        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_download(dest: Path) -> None:
            started.set()
            await release.wait()
            shutil.copyfile(source_pptx, dest)

        async def run_concurrent() -> None:
            task1 = asyncio.create_task(
                pipeline.process(
                    bot=bot,
                    chat_id=1,
                    user_id=1,
                    course_name="Umum",
                    original_filename="a.pptx",
                    output_format="html",
                    download_fn=slow_download,
                )
            )
            await started.wait()
            assert pipeline.is_busy is True

            with pytest.raises(PipelineBusyError, match="Masih memproses"):
                await pipeline.process(
                    bot=bot,
                    chat_id=1,
                    user_id=1,
                    course_name="Umum",
                    original_filename="b.pptx",
                    output_format="html",
                    download_fn=slow_download,
                )

            release.set()
            await task1
            assert pipeline.is_busy is False

        asyncio.run(run_concurrent())


class TestFormatCallbackHandler:
    def test_callback_handler_runs_pipeline_and_sends_completion(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        source_pptx = create_sample_pptx(tmp_path / "source.pptx")

        storage = MaterialStorage(tmp_path / "data")
        llm_client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.5-flash-lite",
            raw_generator=lambda _p, _s: _make_sample_package_json(),
        )
        pipeline = StudyPipeline(
            storage=storage,
            llm_client=llm_client,
            max_quiz_polls=3,
            poll_delay_seconds=0.0,
        )

        async def fake_download(custom_path: str) -> None:
            shutil.copyfile(source_pptx, custom_path)

        tg_file = SimpleNamespace(download_to_drive=AsyncMock(side_effect=fake_download))
        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=tg_file),
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )

        job = PendingJob(
            job_id="abc1234567",
            user_id=111111,
            chat_id=111111,
            file_id="tg-file-1",
            file_name="Kuliah_PID.pptx",
            file_size=source_pptx.stat().st_size,
            course_name="Sistem Kendali",
            created_at=datetime.now(),
        )
        ctx = SimpleNamespace(
            bot=bot,
            bot_data={"pipeline": pipeline, "pending_jobs": {job.job_id: job}},
        )

        query = SimpleNamespace(
            data="fmt:abc1234567:html",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=query,
        )

        asyncio.run(format_callback_handler(update, ctx))

        assert job.job_id not in ctx.bot_data["pending_jobs"]
        assert bot.send_document.await_count == 2
        assert bot.send_poll.await_count == 3
        bot.send_message.assert_awaited_once()
        assert "Paket belajar selesai" in bot.send_message.await_args.kwargs["text"]

    def test_callback_handler_reports_quota_error_gracefully(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        source_pptx = create_sample_pptx(tmp_path / "source.pptx")

        def raise_quota(_p: str, _s: type) -> str:
            raise LLMQuotaError("Kuota gratis Gemini habis, coba lagi nanti.")

        pipeline = StudyPipeline(
            storage=MaterialStorage(tmp_path / "data"),
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=raise_quota,
            ),
        )

        async def fake_download(custom_path: str) -> None:
            shutil.copyfile(source_pptx, custom_path)

        tg_file = SimpleNamespace(download_to_drive=AsyncMock(side_effect=fake_download))
        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=tg_file),
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )
        job = PendingJob(
            job_id="quota12345",
            user_id=111111,
            chat_id=111111,
            file_id="tg-file-q",
            file_name="Kuliah.pptx",
            file_size=1000,
            course_name="Umum",
            created_at=datetime.now(),
        )
        ctx = SimpleNamespace(
            bot=bot,
            bot_data={"pipeline": pipeline, "pending_jobs": {job.job_id: job}},
        )
        query = SimpleNamespace(
            data="fmt:quota12345:html",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=query,
        )

        asyncio.run(format_callback_handler(update, ctx))

        last_status = query.edit_message_text.await_args_list[-1].args[0]
        assert "Kuota gratis Gemini habis" in last_status

    def test_document_handler_rejects_when_pipeline_busy(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        reply_mock = AsyncMock()
        fake_pipeline = SimpleNamespace(is_busy=True)
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(
                chat_id=111111,
                document=SimpleNamespace(
                    file_id="f1", file_name="x.pptx", file_size=500
                ),
                caption="Umum",
                reply_text=reply_mock,
            ),
        )
        ctx = SimpleNamespace(bot_data={"pipeline": fake_pipeline, "pending_jobs": {}})

        asyncio.run(document_handler(update, ctx))
        reply_mock.assert_awaited_once()
        assert "Masih memproses materi sebelumnya" in reply_mock.await_args.args[0]
