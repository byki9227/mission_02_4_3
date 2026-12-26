"""Tests for Blogger posts.insert cooldown and daily publish caps."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.blogger_insert_guard import (
    GUARD_STATE_PATH,
    daily_insert_limit_reached,
    insert_block_reason,
    insert_cooldown_active,
    is_insert_restriction_error,
    record_insert_restriction,
    record_insert_success,
)

KST = timezone(timedelta(hours=9))


def test_insert_restriction_error_detects_blogger_403() -> None:
    assert is_insert_restriction_error("The caller does not have permission")
    assert is_insert_restriction_error("PERMISSION_DENIED")
    assert not is_insert_restriction_error("timeout")


def test_insert_cooldown_blocks_new_posts_for_seven_days(tmp_path: Path) -> None:
    path = tmp_path / "guard.json"
    now = datetime(2026, 12, 26, 16, 0, tzinfo=KST)
    record_insert_restriction("The caller does not have permission", now=now, path=path)
    assert insert_cooldown_active(now=now + timedelta(days=6), path=path) is True
    reason = insert_block_reason(now=now + timedelta(days=1), path=path)
    assert reason is not None
    assert "posts.insert" in reason
    assert insert_cooldown_active(now=now + timedelta(days=7, minutes=1), path=path) is False


def test_default_floor_blocks_insert_without_runtime_file(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "missing-guard.json"
    monkeypatch.setattr("src.blogger_insert_guard.GUARD_STATE_PATH", missing)
    monkeypatch.delenv("BLOGGER_INSERT_BLOCKED_UNTIL", raising=False)
    now = datetime(2026, 12, 26, 16, 40, tzinfo=KST)
    assert insert_cooldown_active(now=now, path=missing) is True
    reason = insert_block_reason(now=now, path=missing)
    assert reason is not None
    assert "posts.insert" in reason


def test_daily_insert_cap_after_recovery(tmp_path: Path) -> None:
    path = tmp_path / "guard.json"
    now = datetime(2026, 12, 26, 16, 0, tzinfo=KST)
    record_insert_success(now=now, path=path)
    record_insert_success(now=now, path=path)
    assert daily_insert_limit_reached(now=now, path=path) is True
    assert insert_block_reason(now=now, path=path) is not None
