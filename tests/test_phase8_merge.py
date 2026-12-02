"""Unit tests for Phase 8.2 (offline): multi-PPTX merge mode (/gabung, /batal, process_batch)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pptx import Presentation

from app import auth
from app.handlers import (
    MAX_MERGE_FILES,
    batal_command,
    document_handler,
    format_callback_handler,
    gabung_command,
    merge_callback_handler,
)
from app.llm import GeminiStudyClient
from app.pipeline import StudyPipeline
from app.pptx_extract import extract_pptx, merge_extractions
from app.storage import MaterialStorage
from tests.fixtures.generate_sample import create_sample_pptx
from tests.test_phase5 import _make_sample_package_json


def _make_mini_pptx(path: Path, title: str, body: str) -> Path:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = title
    slide.placeholders[1].text_frame.text = body
    prs.save(str(path))
    return path


class TestMergeExtraction:
    def test_merge_extractions_renumbers_slides_and_images_cleanly(
        self, tmp_path: Path
    ) -> None:
        p1 = create_sample_pptx(tmp_path / "Bab1_PID.pptx")
        p2 = _make_mini_pptx(
            tmp_path / "Bab2_Tuning.pptx",
            "Metode Ziegler-Nichols",
            "Tuning PID menggunakan osilasi kritis untuk mendapatkan nilai Ku dan Tu.",
        )

        r1 = extract_pptx(p1, extract_images=True)
        r2 = extract_pptx(p2, extract_images=True)

        md_out = tmp_path / "merged_extracted.md"
        merged = merge_extractions(
            [r1, r2],
            combined_name="Bab1_PID.pptx, Bab2_Tuning.pptx",
            output_md_path=md_out,
        )

        assert merged.total_slides == 6
        assert [s.number for s in merged.slides] == [1, 2, 3, 4, 5, 6]
        assert merged.slides[0].title.startswith("[Bab1_PID]")
        assert merged.slides[5].title == "[Bab2_Tuning] Metode Ziegler-Nichols"
        assert md_out.exists()
        md_text = md_out.read_text(encoding="utf-8")
        assert "Ziegler-Nichols" in md_text
        assert "Sensor Suhu Thermocouple" in md_text


class TestMergePipelineAndHandlers:
    def test_full_gabung_flow_collect_confirm_and_process_batch(
        self, tmp_path: Path
    ) -> None:
        auth.configure_allowed_users([111111])
        p1 = _make_mini_pptx(
            tmp_path / "Bab1.pptx",
            "Dasar Farmasi",
            "Pengelolaan obat mencakup perencanaan, pengadaan, penyimpanan, dan distribusi.",
        )
        p2 = _make_mini_pptx(
            tmp_path / "Bab2.pptx",
            "Donasi Obat WHO",
            "Obat donasi wajib memiliki masa kedaluwarsa minimal dua tahun saat diterima.",
        )

        file_map = {"fid-1": p1, "fid-2": p2}

        async def fake_get_file(file_id: str):
            src = file_map[file_id]

            async def _dl(custom_path: str) -> None:
                shutil.copyfile(src, custom_path)

            return SimpleNamespace(download_to_drive=AsyncMock(side_effect=_dl))

        bot = SimpleNamespace(
            get_file=AsyncMock(side_effect=fake_get_file),
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )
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
        ctx = SimpleNamespace(
            bot=bot,
            args=["Farmasi", "Bencana"],
            bot_data={"pipeline": pipeline, "pending_jobs": {}, "merge_sessions": {}},
        )

        # Step 1: /gabung Farmasi Bencana
        reply1 = AsyncMock()
        u_gabung = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            effective_message=SimpleNamespace(chat_id=111111, reply_text=reply1),
        )
        asyncio.run(gabung_command(u_gabung, ctx))
        assert 111111 in ctx.bot_data["merge_sessions"]
        assert ctx.bot_data["merge_sessions"][111111].course_name == "Farmasi Bencana"

        # Step 2: Upload 2 .pptx files during merge mode
        for fid, fname in [("fid-1", "Bab1.pptx"), ("fid-2", "Bab2.pptx")]:
            reply_doc = AsyncMock()
            u_doc = SimpleNamespace(
                effective_user=SimpleNamespace(id=111111),
                effective_message=SimpleNamespace(
                    chat_id=111111,
                    document=SimpleNamespace(file_id=fid, file_name=fname, file_size=5000),
                    caption="",
                    reply_text=reply_doc,
                ),
            )
            asyncio.run(document_handler(u_doc, ctx))

        assert len(ctx.bot_data["merge_sessions"][111111].files) == 2

        # Step 3: Click "Selesai & Pilih Format"
        merge_query = SimpleNamespace(
            data="merge:done",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        u_merge_done = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=merge_query,
        )
        asyncio.run(merge_callback_handler(u_merge_done, ctx))
        assert 111111 not in ctx.bot_data["merge_sessions"]
        assert len(ctx.bot_data["pending_jobs"]) == 1

        job_id = next(iter(ctx.bot_data["pending_jobs"]))
        job = ctx.bot_data["pending_jobs"][job_id]
        assert job.is_multi_file is True

        # Step 4: Choose HTML format -> process_batch runs end-to-end
        fmt_query = SimpleNamespace(
            data=f"fmt:{job_id}:html",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        u_fmt = SimpleNamespace(
            effective_user=SimpleNamespace(id=111111),
            callback_query=fmt_query,
        )
        asyncio.run(format_callback_handler(u_fmt, ctx))

        assert bot.send_document.await_count == 2  # summary HTML + flashcard HTML
        assert bot.send_poll.await_count == 3
        bot.send_message.assert_awaited_once()

        # Verify saved folder contains both PPTX originals + combined extracted.md + result.json
        saved_folders = list((tmp_path / "data" / "Farmasi_Bencana").iterdir())
        assert len(saved_folders) == 1
        saved = saved_folders[0]
        assert (saved / "01_Bab1.pptx").exists()
        assert (saved / "02_Bab2.pptx").exists()
        assert (saved / "extracted.md").exists()
        assert (saved / "result.json").exists()
        combined_md = (saved / "extracted.md").read_text(encoding="utf-8")
        assert "[Bab1] Dasar Farmasi" in combined_md
        assert "[Bab2] Donasi Obat WHO" in combined_md

    def test_batal_command_and_max_merge_limit(self, tmp_path: Path) -> None:
        auth.configure_allowed_users([111111])
        ctx = SimpleNamespace(
            bot=SimpleNamespace(),
            args=[],
            bot_data={"merge_sessions": {}, "pending_jobs": {}},
        )
        reply_start = AsyncMock()
        asyncio.run(
            gabung_command(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=111111),
                    effective_message=SimpleNamespace(chat_id=111111, reply_text=reply_start),
                ),
                ctx,
            )
        )

        # Fill up to MAX_MERGE_FILES + 1 -> extra file rejected politely
        last_reply = AsyncMock()
        for i in range(MAX_MERGE_FILES + 1):
            last_reply = AsyncMock()
            asyncio.run(
                document_handler(
                    SimpleNamespace(
                        effective_user=SimpleNamespace(id=111111),
                        effective_message=SimpleNamespace(
                            chat_id=111111,
                            document=SimpleNamespace(
                                file_id=f"f{i}", file_name=f"m{i}.pptx", file_size=500
                            ),
                            caption="",
                            reply_text=last_reply,
                        ),
                    ),
                    ctx,
                )
            )
        assert f"Maksimal {MAX_MERGE_FILES}" in last_reply.await_args.args[0]

        # /batal cancels active session
        reply_cancel = AsyncMock()
        asyncio.run(
            batal_command(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=111111),
                    effective_message=SimpleNamespace(chat_id=111111, reply_text=reply_cancel),
                ),
                ctx,
            )
        )
        assert 111111 not in ctx.bot_data["merge_sessions"]
        assert "dibatalkan" in reply_cancel.await_args.args[0]
