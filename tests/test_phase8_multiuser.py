"""Unit tests for Phase 8.3 (offline): multi-user allowlist, daily quota, /kuota, and per-user isolation."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import auth
from app.auth import DailyQuotaTracker
from app.config import ConfigError, load_settings
from app.handlers import (
    document_handler,
    format_callback_handler,
    kuota_command,
    riwayat_command,
)
from app.llm import GeminiStudyClient, LLMQuotaError
from app.pipeline import PendingJob, StudyPipeline
from app.storage import MaterialStorage
from tests.fixtures.generate_sample import create_sample_pptx
from tests.test_phase5 import _make_sample_package_json


class TestMultiUserConfigAndTracker:
    def test_config_parses_multiuser_options(self) -> None:
        base = {
            "TELEGRAM_BOT_TOKEN": "tok",
            "ALLOWED_USER_IDS": "111, 222",
            "GEMINI_API_KEY": "key",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
        }
        default_s = load_settings(base)
        assert default_s.admin_user_ids == frozenset()
        assert default_s.daily_limit_per_user == 0
        assert default_s.per_user_storage is False

        multi_s = load_settings(
            {
                **base,
                "ADMIN_USER_IDS": "111",
                "DAILY_LIMIT_PER_USER": "3",
                "PER_USER_STORAGE": "true",
            }
        )
        assert multi_s.admin_user_ids == frozenset({111})
        assert multi_s.daily_limit_per_user == 3
        assert multi_s.per_user_storage is True

        with pytest.raises(ConfigError, match="DAILY_LIMIT_PER_USER"):
            load_settings({**base, "DAILY_LIMIT_PER_USER": "-2"})

    def test_daily_quota_tracker_persists_resets_next_day_and_exempts_admin(
        self, tmp_path: Path
    ) -> None:
        usage_file = tmp_path / "_usage.json"
        day1 = date(2026, 12, 2)
        day2 = date(2026, 12, 3)

        tracker = DailyQuotaTracker(usage_file)
        assert tracker.check_quota(222, limit=2, today=day1).allowed is True

        tracker.record_usage(222, today=day1)
        tracker.record_usage(222, today=day1)

        # Reload from disk to verify persistence across bot restarts
        reloaded = DailyQuotaTracker(usage_file)
        st_blocked = reloaded.check_quota(222, limit=2, today=day1)
        assert st_blocked.allowed is False
        assert st_blocked.used == 2
        assert st_blocked.remaining == 0

        # Admin is always allowed even past limit
        st_admin = reloaded.check_quota(222, limit=2, is_admin_user=True, today=day1)
        assert st_admin.allowed is True
        assert st_admin.is_unlimited is True

        # Next calendar day resets automatically
        st_next_day = reloaded.check_quota(222, limit=2, today=day2)
        assert st_next_day.allowed is True
        assert st_next_day.used == 0
        assert st_next_day.remaining == 2

    def test_daily_quota_tracker_recovers_from_corrupt_json(self, tmp_path: Path) -> None:
        usage_file = tmp_path / "_usage.json"
        usage_file.write_text("{corrupt", encoding="utf-8")
        tracker = DailyQuotaTracker(usage_file)
        assert tracker.get_used_today(111) == 0


class TestMultiUserHandlersAndIsolation:
    def _make_settings(self, tmp_path: Path, *, limit: int = 2, per_user: bool = True):
        return load_settings(
            {
                "TELEGRAM_BOT_TOKEN": "tok",
                "ALLOWED_USER_IDS": "111, 222",
                "ADMIN_USER_IDS": "111",
                "DAILY_LIMIT_PER_USER": str(limit),
                "PER_USER_STORAGE": "true" if per_user else "false",
                "GEMINI_API_KEY": "key",
                "GEMINI_MODEL": "gemini-3.5-flash-lite",
                "DATA_DIR": str(tmp_path / "data"),
            }
        )

    def test_kuota_command_shows_remaining_for_user_and_unlimited_for_admin(
        self, tmp_path: Path
    ) -> None:
        settings = self._make_settings(tmp_path, limit=3)
        auth.configure_allowed_users(settings.allowed_user_ids)
        auth.configure_admin_users(settings.admin_user_ids)
        tracker = DailyQuotaTracker(tmp_path / "_usage.json")
        tracker.record_usage(222)

        ctx = SimpleNamespace(bot_data={"settings": settings, "quota_tracker": tracker})

        # Regular user (222)
        reply_user = AsyncMock()
        asyncio.run(
            kuota_command(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=222),
                    effective_message=SimpleNamespace(reply_text=reply_user),
                ),
                ctx,
            )
        )
        assert "1 / 3 materi" in reply_user.await_args.args[0]
        assert "Sisa kuota hari ini: <b>2 materi</b>" in reply_user.await_args.args[0]

        # Admin (111)
        reply_admin = AsyncMock()
        asyncio.run(
            kuota_command(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=111),
                    effective_message=SimpleNamespace(reply_text=reply_admin),
                ),
                ctx,
            )
        )
        assert "Tanpa batas" in reply_admin.await_args.args[0]

    def test_document_upload_blocked_when_daily_limit_reached(
        self, tmp_path: Path
    ) -> None:
        settings = self._make_settings(tmp_path, limit=1)
        auth.configure_allowed_users(settings.allowed_user_ids)
        auth.configure_admin_users(settings.admin_user_ids)
        tracker = DailyQuotaTracker(tmp_path / "_usage.json")
        tracker.record_usage(222)

        reply = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=222),
            effective_message=SimpleNamespace(
                chat_id=222,
                document=SimpleNamespace(file_id="f1", file_name="kuliah.pptx", file_size=500),
                caption="Farmasi",
                reply_text=reply,
            ),
        )
        ctx = SimpleNamespace(
            bot_data={"settings": settings, "quota_tracker": tracker, "pending_jobs": {}}
        )
        asyncio.run(document_handler(update, ctx))

        reply.assert_awaited_once()
        assert "Batas pemakaian harianmu (1/1 materi hari ini)" in reply.await_args.args[0]
        assert ctx.bot_data["pending_jobs"] == {}

    def test_quota_charged_only_on_success_not_on_llm_error(
        self, tmp_path: Path
    ) -> None:
        settings = self._make_settings(tmp_path, limit=2)
        auth.configure_allowed_users(settings.allowed_user_ids)
        auth.configure_admin_users(settings.admin_user_ids)
        tracker = DailyQuotaTracker(tmp_path / "_usage.json")
        source_pptx = create_sample_pptx(tmp_path / "src.pptx")

        async def fake_dl(custom_path: str) -> None:
            shutil.copyfile(source_pptx, custom_path)

        tg_file = SimpleNamespace(download_to_drive=AsyncMock(side_effect=fake_dl))
        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=tg_file),
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )

        # Case 1: LLM fails -> usage stays 0
        failing_pipe = StudyPipeline(
            storage=MaterialStorage(settings.data_dir, per_user_dir=True),
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=lambda _p, _s: (_ for _ in ()).throw(LLMQuotaError("kuota habis")),
            ),
        )
        job_fail = PendingJob(
            job_id="fail123456",
            user_id=222,
            chat_id=222,
            file_id="f1",
            file_name="a.pptx",
            file_size=500,
            course_name="Farmasi",
            created_at=datetime.now(),
        )
        ctx_fail = SimpleNamespace(
            bot=bot,
            bot_data={
                "settings": settings,
                "quota_tracker": tracker,
                "pipeline": failing_pipe,
                "pending_jobs": {job_fail.job_id: job_fail},
            },
        )
        asyncio.run(
            format_callback_handler(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=222),
                    callback_query=SimpleNamespace(
                        data="fmt:fail123456:html",
                        answer=AsyncMock(),
                        edit_message_text=AsyncMock(),
                    ),
                ),
                ctx_fail,
            )
        )
        assert tracker.get_used_today(222) == 0

        # Case 2: Pipeline succeeds -> usage increments to 1
        ok_pipe = StudyPipeline(
            storage=MaterialStorage(settings.data_dir, per_user_dir=True),
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                raw_generator=lambda _p, _s: _make_sample_package_json(),
            ),
            max_quiz_polls=2,
            poll_delay_seconds=0.0,
        )
        job_ok = PendingJob(
            job_id="ok12345678",
            user_id=222,
            chat_id=222,
            file_id="f2",
            file_name="a.pptx",
            file_size=500,
            course_name="Farmasi",
            created_at=datetime.now(),
        )
        ctx_ok = SimpleNamespace(
            bot=bot,
            bot_data={
                "settings": settings,
                "quota_tracker": tracker,
                "pipeline": ok_pipe,
                "pending_jobs": {job_ok.job_id: job_ok},
            },
        )
        asyncio.run(
            format_callback_handler(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=222),
                    callback_query=SimpleNamespace(
                        data="fmt:ok12345678:html",
                        answer=AsyncMock(),
                        edit_message_text=AsyncMock(),
                    ),
                ),
                ctx_ok,
            )
        )
        assert tracker.get_used_today(222) == 1

    def test_per_user_storage_isolates_riwayat_between_users(
        self, tmp_path: Path
    ) -> None:
        settings = self._make_settings(tmp_path, limit=5, per_user=True)
        auth.configure_allowed_users(settings.allowed_user_ids)
        storage = MaterialStorage(settings.data_dir, per_user_dir=True)

        p_u1 = storage.create_session_paths(
            course_name="Farmasi", original_filename="Milik_User_111.pptx", user_id=111
        )
        p_u1.result_json.write_text(
            json.dumps({"judul_materi": "Materi Rahasia User 111", "flashcard": [], "quiz": []}),
            encoding="utf-8",
        )

        p_u2 = storage.create_session_paths(
            course_name="Kimia", original_filename="Milik_User_222.pptx", user_id=222
        )
        p_u2.result_json.write_text(
            json.dumps({"judul_materi": "Materi Rahasia User 222", "flashcard": [], "quiz": []}),
            encoding="utf-8",
        )

        ctx = SimpleNamespace(bot_data={"storage": storage, "settings": settings})
        reply_111 = AsyncMock()
        asyncio.run(
            riwayat_command(
                SimpleNamespace(
                    effective_user=SimpleNamespace(id=111),
                    effective_message=SimpleNamespace(reply_text=reply_111),
                ),
                ctx,
            )
        )
        text_111 = reply_111.await_args.args[0]
        assert "Materi Rahasia User 111" in text_111
        assert "Materi Rahasia User 222" not in text_111
