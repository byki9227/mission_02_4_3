"""Tests for Blogger API write-health daily checks, hourly retries, and balloon alerts."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.blogger_write_health import (
    dismiss_blogger_write_balloon,
    tick_blogger_write_health,
)

KST = timezone(timedelta(hours=9))


def _probe(ok: bool, detail: str = "probe"):
    def _run() -> tuple[bool, str]:
        return ok, detail

    return _run


def test_daily_success_keeps_balloon_hidden(tmp_path: Path) -> None:
    path = tmp_path / "health.json"
    now = datetime(2026, 12, 24, 10, 0, tzinfo=KST)
    result = tick_blogger_write_health(now=now, probe=_probe(True), path=path)
    assert result["write_ok"] is True
    assert result["show_balloon"] is False
    assert result["phase"] == "idle"


def test_failed_daily_check_starts_hourly_retries(tmp_path: Path) -> None:
    path = tmp_path / "health.json"
    now = datetime(2026, 12, 24, 10, 0, tzinfo=KST)
    result = tick_blogger_write_health(now=now, probe=_probe(False, "403"), path=path)
    assert result["write_ok"] is False
    assert result["phase"] == "hourly_retry"
    assert result["hourly_retries_done"] == 0
    assert result["show_balloon"] is False

    later = tick_blogger_write_health(now=now + timedelta(minutes=30), probe=_probe(False, "403"), path=path)
    assert later["phase"] == "hourly_retry"
    assert later["hourly_retries_done"] == 0


def test_three_hourly_failures_wait_until_next_day(tmp_path: Path) -> None:
    path = tmp_path / "health.json"
    start = datetime(2026, 12, 24, 10, 0, tzinfo=KST)
    tick_blogger_write_health(now=start, probe=_probe(False, "403"), path=path)
    for hour in (1, 2, 3):
        result = tick_blogger_write_health(
            now=start + timedelta(hours=hour),
            probe=_probe(False, "403"),
            path=path,
        )
    assert result["hourly_retries_done"] == 3
    assert result["phase"] == "wait_next_day"
    assert result["show_balloon"] is False


def test_balloon_appears_after_72_blocked_hours(tmp_path: Path) -> None:
    path = tmp_path / "health.json"
    start = datetime(2026, 12, 24, 10, 0, tzinfo=KST)
    tick_blogger_write_health(now=start, probe=_probe(False, "403"), path=path)
    result = tick_blogger_write_health(
        now=start + timedelta(hours=72),
        probe=_probe(False, "403"),
        path=path,
    )
    assert result["write_ok"] is False
    assert result["show_balloon"] is True
    assert result["blocked_hours"] >= 72


def test_dismiss_balloon_retries_then_shows_again_on_failure(tmp_path: Path) -> None:
    path = tmp_path / "health.json"
    start = datetime(2026, 12, 24, 10, 0, tzinfo=KST)
    tick_blogger_write_health(now=start, probe=_probe(False, "403"), path=path)
    blocked = tick_blogger_write_health(
        now=start + timedelta(hours=72),
        probe=_probe(False, "403"),
        path=path,
    )
    assert blocked["show_balloon"] is True

    first = dismiss_blogger_write_balloon(
        now=start + timedelta(hours=72, minutes=1),
        probe=_probe(False, "403"),
        path=path,
    )
    assert first["show_balloon"] is False
    assert first["hourly_retries_done"] == 1
    second = tick_blogger_write_health(
        now=start + timedelta(hours=73, minutes=1),
        probe=_probe(False, "403"),
        path=path,
    )
    third = tick_blogger_write_health(
        now=start + timedelta(hours=74, minutes=1),
        probe=_probe(False, "403"),
        path=path,
    )
    assert second["show_balloon"] is False
    assert third["hourly_retries_done"] == 3
    assert third["show_balloon"] is True


def test_success_after_failures_hides_balloon(tmp_path: Path) -> None:
    path = tmp_path / "health.json"
    start = datetime(2026, 12, 24, 10, 0, tzinfo=KST)
    tick_blogger_write_health(now=start, probe=_probe(False, "403"), path=path)
    recovered = tick_blogger_write_health(
        now=start + timedelta(hours=1),
        probe=_probe(True),
        path=path,
    )
    assert recovered["write_ok"] is True
    assert recovered["show_balloon"] is False
    assert recovered["phase"] == "idle"
