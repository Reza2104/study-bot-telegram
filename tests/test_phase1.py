"""Unit tests for Phase 1: config, auth, handlers, and logging setup."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import auth
from app.config import ConfigError, load_settings
from app.handlers import (
    BANTUAN_MESSAGE,
    FALLBACK_ALLOWED_MESSAGE,
    START_MESSAGE,
    bantuan_command,
    fallback_message_handler,
    id_command,
    start_command,
)
from app.main import build_application, setup_logging


def _base_env(**overrides: str) -> dict[str, str]:
    env = {
        "TELEGRAM_BOT_TOKEN": "dummy-bot-token-for-unit-test",
        "ALLOWED_USER_IDS": "111111, 222222",
        "GEMINI_API_KEY": "dummy-gemini-key-for-unit-test",
        "GEMINI_MODEL": "gemini-3.8-flash",
        "DATA_DIR": "./data",
        "MAX_QUIZ_POLLS": "10",
        "PODCAST_TARGET_MINUTES": "6",
    }
    env.update(overrides)
    return env


def _fake_update(user_id: int) -> tuple[SimpleNamespace, AsyncMock]:
    reply_mock = AsyncMock()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_message=SimpleNamespace(reply_text=reply_mock),
    )
    return update, reply_mock


class TestConfig:
    def test_load_settings_valid(self) -> None:
        settings = load_settings(_base_env())
        assert settings.allowed_user_ids == frozenset({111111, 222222})
        assert settings.gemini_model == "gemini-3.8-flash"
        assert settings.max_quiz_polls == 10
        assert settings.podcast_target_minutes == 6
        assert isinstance(settings.data_dir, Path)

    def test_load_settings_hides_secrets_in_repr(self) -> None:
        settings = load_settings(_base_env())
        text = repr(settings)
        assert "dummy-bot-token-for-unit-test" not in text
        assert "dummy-gemini-key-for-unit-test" not in text

    def test_load_settings_empty_allowed_ids_is_allowed_for_initial_setup(self) -> None:
        settings = load_settings(_base_env(ALLOWED_USER_IDS=""))
        assert settings.allowed_user_ids == frozenset()

    @pytest.mark.parametrize(
        "missing_key",
        ["TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "GEMINI_MODEL"],
    )
    def test_load_settings_fails_fast_when_required_missing(
        self, missing_key: str
    ) -> None:
        env = _base_env(**{missing_key: ""})
        with pytest.raises(ConfigError, match=missing_key):
            load_settings(env)

    @pytest.mark.parametrize("bad_ids", ["abc", "123,notanumber", "-5", "0"])
    def test_load_settings_invalid_allowed_ids(self, bad_ids: str) -> None:
        with pytest.raises(ConfigError):
            load_settings(_base_env(ALLOWED_USER_IDS=bad_ids))

    @pytest.mark.parametrize("bad_num", ["0", "-3", "ten"])
    def test_load_settings_invalid_max_quiz_polls(self, bad_num: str) -> None:
        with pytest.raises(ConfigError):
            load_settings(_base_env(MAX_QUIZ_POLLS=bad_num))


class TestAuth:
    def test_is_allowed_fail_closed_when_empty(self) -> None:
        auth.configure_allowed_users([])
        assert auth.is_allowed(123456) is False
        assert auth.is_allowed(None) is False

    def test_is_allowed_matches_configured_ids(self) -> None:
        auth.configure_allowed_users([111111, 222222])
        assert auth.is_allowed(111111) is True
        assert auth.is_allowed(222222) is True
        assert auth.is_allowed(999999) is False
        assert auth.is_allowed(None) is False


class TestHandlers:
    def test_id_command_open_to_everyone(self) -> None:
        auth.configure_allowed_users([111111])
        update, reply_mock = _fake_update(999999)

        asyncio.run(id_command(update, SimpleNamespace()))

        reply_mock.assert_awaited_once()
        args, _kwargs = reply_mock.await_args
        assert "999999" in args[0]

    def test_start_blocked_for_unauthorized_user(self) -> None:
        auth.configure_allowed_users([111111])
        update, reply_mock = _fake_update(999999)

        asyncio.run(start_command(update, SimpleNamespace()))

        reply_mock.assert_awaited_once_with(auth.UNAUTHORIZED_MESSAGE)

    def test_start_allowed_for_owner(self) -> None:
        auth.configure_allowed_users([111111])
        update, reply_mock = _fake_update(111111)

        asyncio.run(start_command(update, SimpleNamespace()))

        reply_mock.assert_awaited_once()
        assert reply_mock.await_args.args[0] == START_MESSAGE

    def test_bantuan_blocked_for_unauthorized_and_allowed_for_owner(self) -> None:
        auth.configure_allowed_users([111111])

        unauth_update, unauth_reply = _fake_update(888888)
        asyncio.run(bantuan_command(unauth_update, SimpleNamespace()))
        unauth_reply.assert_awaited_once_with(auth.UNAUTHORIZED_MESSAGE)

        owner_update, owner_reply = _fake_update(111111)
        asyncio.run(bantuan_command(owner_update, SimpleNamespace()))
        assert owner_reply.await_args.args[0] == BANTUAN_MESSAGE

    def test_fallback_message_enforces_auth(self) -> None:
        auth.configure_allowed_users([111111])

        unauth_update, unauth_reply = _fake_update(777777)
        asyncio.run(fallback_message_handler(unauth_update, SimpleNamespace()))
        unauth_reply.assert_awaited_once_with(auth.UNAUTHORIZED_MESSAGE)

        owner_update, owner_reply = _fake_update(111111)
        asyncio.run(fallback_message_handler(owner_update, SimpleNamespace()))
        assert owner_reply.await_args.args[0] == FALLBACK_ALLOWED_MESSAGE


class TestMainSetup:
    def test_setup_logging_creates_file_and_silences_httpx(
        self, tmp_path: Path
    ) -> None:
        logs_dir = tmp_path / "logs"
        setup_logging(logs_dir)
        logging.getLogger("test_phase1").info("hello log")

        # Flush and close file handlers before asserting so Windows unlocks the file.
        for handler in list(logging.getLogger().handlers):
            handler.flush()
            handler.close()
            logging.getLogger().removeHandler(handler)

        log_file = logs_dir / "bot.log"
        assert log_file.exists()
        assert "hello log" in log_file.read_text(encoding="utf-8")
        assert logging.getLogger("httpx").level == logging.WARNING
        assert logging.getLogger("httpcore").level == logging.WARNING

    def test_build_application_registers_handlers(self, tmp_path: Path) -> None:
        settings = load_settings(_base_env(DATA_DIR=str(tmp_path / "data")))
        app = build_application(settings)
        assert app.bot_data["settings"] == settings
        assert len(app.handlers[0]) >= 4
