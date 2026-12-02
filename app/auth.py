"""Access control and per-user daily rate limiting module (FR-01, FR-02, Phase 8.3)."""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

UNAUTHORIZED_MESSAGE = (
    "Maaf, bot ini hanya untuk penggunaan pribadi dan akunmu belum terdaftar.\n"
    "Jika kamu adalah pemilik bot, kirim perintah /id untuk melihat ID Telegram-mu "
    "lalu masukkan ke ALLOWED_USER_IDS di file .env."
)

_configured_allowed_user_ids: frozenset[int] = frozenset()
_configured_admin_user_ids: frozenset[int] = frozenset()


def configure_allowed_users(user_ids: Iterable[int]) -> None:
    """Set the module-level allowlist of Telegram user IDs."""
    global _configured_allowed_user_ids
    _configured_allowed_user_ids = frozenset(int(uid) for uid in user_ids)


def get_allowed_users() -> frozenset[int]:
    """Return the currently configured allowlist."""
    return _configured_allowed_user_ids


def configure_admin_users(user_ids: Iterable[int]) -> None:
    """Set the module-level admin IDs (exempt from daily per-user limits)."""
    global _configured_admin_user_ids
    _configured_admin_user_ids = frozenset(int(uid) for uid in user_ids)


def get_admin_users() -> frozenset[int]:
    """Return the currently configured admin user IDs."""
    return _configured_admin_user_ids


def is_allowed(
    user_id: int | None,
    allowed_user_ids: Collection[int] | None = None,
) -> bool:
    """Return True if user_id is authorized to use the bot.

    Fail-closed: returns False when user_id is None or allowlist is empty.
    """
    if user_id is None:
        return False
    allowlist = (
        _configured_allowed_user_ids
        if allowed_user_ids is None
        else allowed_user_ids
    )
    return user_id in allowlist


def is_admin(
    user_id: int | None,
    admin_user_ids: Collection[int] | None = None,
) -> bool:
    """Return True if user_id is configured as an admin (exempt from daily quota)."""
    if user_id is None:
        return False
    admins = (
        _configured_admin_user_ids
        if admin_user_ids is None
        else admin_user_ids
    )
    return user_id in admins


@dataclass(frozen=True)
class QuotaStatus:
    """Daily usage quota decision for a single user."""

    allowed: bool
    used: int
    limit: int
    remaining: int | None
    is_unlimited: bool


class DailyQuotaTracker:
    """Tracks per-user daily material processing counts, persisted in JSON."""

    def __init__(self, storage_path: Path | None = None) -> None:
        self.storage_path = Path(storage_path) if storage_path is not None else None
        self._usage: dict[str, dict[str, int]] = {}
        self._load()

    def _load(self) -> None:
        if self.storage_path is None or not self.storage_path.exists():
            return
        try:
            raw = json.loads(self.storage_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cleaned: dict[str, dict[str, int]] = {}
                for day_key, counts in raw.items():
                    if isinstance(day_key, str) and isinstance(counts, dict):
                        cleaned[day_key] = {
                            str(uid): int(cnt)
                            for uid, cnt in counts.items()
                            if isinstance(cnt, int) and cnt >= 0
                        }
                self._usage = cleaned
        except Exception:
            logger.warning(
                "File kuota '%s' rusak/tidak terbaca; mulai dari hitungan kosong.",
                self.storage_path,
            )
            self._usage = {}

    def _save(self, *, today: date) -> None:
        if self.storage_path is None:
            return
        # Prune entries older than 7 days to keep the file tiny.
        cutoff = (today - timedelta(days=7)).isoformat()
        pruned = {
            day_key: counts
            for day_key, counts in self._usage.items()
            if day_key >= cutoff
        }
        self._usage = pruned
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            self.storage_path.write_text(
                json.dumps(self._usage, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("Gagal menyimpan catatan kuota harian.", exc_info=True)

    def get_used_today(self, user_id: int, *, today: date | None = None) -> int:
        day_key = (today or date.today()).isoformat()
        return self._usage.get(day_key, {}).get(str(user_id), 0)

    def check_quota(
        self,
        user_id: int,
        *,
        limit: int,
        is_admin_user: bool = False,
        today: date | None = None,
    ) -> QuotaStatus:
        used = self.get_used_today(user_id, today=today)
        if limit <= 0 or is_admin_user:
            return QuotaStatus(
                allowed=True,
                used=used,
                limit=limit,
                remaining=None,
                is_unlimited=True,
            )

        remaining = max(0, limit - used)
        return QuotaStatus(
            allowed=used < limit,
            used=used,
            limit=limit,
            remaining=remaining,
            is_unlimited=False,
        )

    def record_usage(
        self,
        user_id: int,
        *,
        count: int = 1,
        today: date | None = None,
    ) -> int:
        ref_day = today or date.today()
        day_key = ref_day.isoformat()
        day_bucket = self._usage.setdefault(day_key, {})
        uid_key = str(user_id)
        day_bucket[uid_key] = day_bucket.get(uid_key, 0) + max(1, count)
        self._save(today=ref_day)
        return day_bucket[uid_key]


def format_quota_exceeded_message(status: QuotaStatus) -> str:
    """User-facing Indonesian message when a user hits their daily limit."""
    return (
        f"Batas pemakaian harianmu ({status.used}/{status.limit} materi hari ini) "
        "sudah tercapai untuk menjaga kuota gratis AI. "
        "Kuota akan direset otomatis besok ya!"
    )


def format_quota_status_message(status: QuotaStatus) -> str:
    """User-facing Indonesian status message for `/kuota`."""
    if status.is_unlimited:
        return (
            f"<b>Status Kuota Harian</b>\n"
            f"• Pemakaian hari ini: <b>{status.used} materi</b>\n"
            f"• Batas harian: <b>Tanpa batas</b> (mode pribadi / admin)"
        )
    return (
        f"<b>Status Kuota Harian</b>\n"
        f"• Pemakaian hari ini: <b>{status.used} / {status.limit} materi</b>\n"
        f"• Sisa kuota hari ini: <b>{status.remaining} materi</b>"
    )
