"""Daily/hourly Google Blogger API write-health monitor with a 72-hour alert balloon."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from src.config import IS_VERCEL, RUNTIME_DIR, load_settings
from src.publishers.blog_publisher import BlogPublisher

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
HEALTH_STATE_PATH = RUNTIME_DIR / ".blogger_write_health.json"
HOURLY_RETRY_LIMIT = 3
BLOCKED_ALERT_HOURS = 72
WORKER_SLEEP_SECONDS = 60

ProbeFn = Callable[[], tuple[bool, str]]
NowFn = Callable[[], datetime]

_STATE_LOCK = threading.Lock()
_WORKER_STARTED = False


def _now_kst() -> datetime:
    return datetime.now(KST)


def _iso(dt: datetime | None) -> str:
    return dt.isoformat(timespec="seconds") if dt else ""


def _parse_iso(raw: str | None) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=KST)
    return parsed.astimezone(KST)


def _default_state() -> dict[str, Any]:
    return {
        "last_success_at": "",
        "blocked_since": "",
        "last_check_at": "",
        "last_check_ok": None,
        "last_error": "",
        "daily_check_date": "",
        "hourly_retries_done": 0,
        "next_check_at": "",
        "phase": "idle",
        "show_balloon": False,
        "balloon_dismissed_at": "",
        "alert_armed": False,
    }


def _read_state(path: Path = HEALTH_STATE_PATH) -> dict[str, Any]:
    state = _default_state()
    if not path.exists():
        return state
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return state
    if isinstance(payload, dict):
        state.update(payload)
    return state


def _write_state(state: dict[str, Any], path: Path = HEALTH_STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _next_kst_day_start(now: datetime) -> datetime:
    tomorrow = (now + timedelta(days=1)).date()
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=KST)


def _blocked_hours(state: dict[str, Any], now: datetime) -> float:
    started = _parse_iso(str(state.get("blocked_since") or ""))
    if not started:
        return 0.0
    return max(0.0, (now - started).total_seconds() / 3600.0)


def _refresh_balloon(state: dict[str, Any], now: datetime) -> None:
    if state.get("last_check_ok") is True:
        state["show_balloon"] = False
        state["alert_armed"] = False
        return
    if state.get("phase") == "post_dismiss_retry":
        state["show_balloon"] = False
        return
    if _blocked_hours(state, now) >= BLOCKED_ALERT_HOURS and state.get("last_check_ok") is False:
        state["alert_armed"] = True
        state["show_balloon"] = True


def probe_blogger_write() -> tuple[bool, str]:
    """Run a live draft create/delete probe against the configured Blogger account."""
    return BlogPublisher(load_settings()).probe_write_access()


def _mark_success(state: dict[str, Any], now: datetime) -> None:
    state["last_check_at"] = _iso(now)
    state["last_check_ok"] = True
    state["last_success_at"] = _iso(now)
    state["last_error"] = ""
    state["blocked_since"] = ""
    state["hourly_retries_done"] = 0
    state["daily_check_date"] = now.date().isoformat()
    state["phase"] = "idle"
    state["next_check_at"] = _iso(_next_kst_day_start(now))
    state["show_balloon"] = False
    state["alert_armed"] = False
    state["balloon_dismissed_at"] = ""


def _mark_failure(state: dict[str, Any], now: datetime, error: str, *, source: str) -> None:
    state["last_check_at"] = _iso(now)
    state["last_check_ok"] = False
    state["last_error"] = (error or "write_failed")[:240]
    if not state.get("blocked_since"):
        state["blocked_since"] = _iso(now)

    if source == "daily":
        state["daily_check_date"] = now.date().isoformat()
        state["hourly_retries_done"] = 0
        state["phase"] = "hourly_retry"
        state["next_check_at"] = _iso(now + timedelta(hours=1))
    elif source in {"hourly_retry", "post_dismiss_retry"}:
        retries = int(state.get("hourly_retries_done") or 0) + 1
        state["hourly_retries_done"] = retries
        if retries < HOURLY_RETRY_LIMIT:
            state["phase"] = source
            state["next_check_at"] = _iso(now + timedelta(hours=1))
        elif source == "post_dismiss_retry":
            state["phase"] = "wait_next_day"
            state["next_check_at"] = _iso(_next_kst_day_start(now))
            state["show_balloon"] = True
            state["alert_armed"] = True
        else:
            state["phase"] = "wait_next_day"
            state["next_check_at"] = _iso(_next_kst_day_start(now))
    _refresh_balloon(state, now)


def _due_source(state: dict[str, Any], now: datetime) -> str | None:
    next_check = _parse_iso(str(state.get("next_check_at") or ""))
    today = now.date().isoformat()
    phase = str(state.get("phase") or "idle")

    if not state.get("last_check_at"):
        return "daily"
    if phase in {"hourly_retry", "post_dismiss_retry"}:
        if next_check is None or now >= next_check:
            return phase
        return None
    if phase == "wait_next_day":
        if today != str(state.get("daily_check_date") or "") and (next_check is None or now >= next_check):
            return "daily"
        return None
    if today != str(state.get("daily_check_date") or ""):
        return "daily"
    return None


def tick_blogger_write_health(
    *,
    now: datetime | None = None,
    probe: ProbeFn | None = None,
    path: Path = HEALTH_STATE_PATH,
    force: bool = False,
) -> dict[str, Any]:
    """Run a due write-health check and return the public status payload."""
    current = now or _now_kst()
    runner = probe or probe_blogger_write
    with _STATE_LOCK:
        state = _read_state(path)
        source = "daily" if force and not state.get("last_check_at") else _due_source(state, current)
        if force and source is None:
            source = str(state.get("phase") or "daily")
            if source in {"idle", "wait_next_day"}:
                source = "daily"
        if source:
            ok, detail = runner()
            if ok:
                _mark_success(state, current)
            else:
                _mark_failure(state, current, detail, source=source)
            _write_state(state, path)
        else:
            _refresh_balloon(state, current)
            _write_state(state, path)
        return public_blogger_write_health(state, current)


def dismiss_blogger_write_balloon(
    *,
    now: datetime | None = None,
    probe: ProbeFn | None = None,
    path: Path = HEALTH_STATE_PATH,
) -> dict[str, Any]:
    """Hide the 72-hour balloon and start a new 3-attempt hourly retry cycle."""
    current = now or _now_kst()
    with _STATE_LOCK:
        state = _read_state(path)
        state["show_balloon"] = False
        state["balloon_dismissed_at"] = _iso(current)
        state["phase"] = "post_dismiss_retry"
        state["hourly_retries_done"] = 0
        state["next_check_at"] = _iso(current)
        _write_state(state, path)
    return tick_blogger_write_health(now=current, probe=probe, path=path)


def public_blogger_write_health(state: dict[str, Any] | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Return UI-safe write-health fields."""
    current = now or _now_kst()
    payload = state or _read_state()
    hours = round(_blocked_hours(payload, current), 2)
    write_ok = payload.get("last_check_ok")
    return {
        "ok": True,
        "write_ok": write_ok,
        "show_balloon": bool(payload.get("show_balloon")),
        "phase": payload.get("phase") or "idle",
        "blocked_hours": hours,
        "hourly_retries_done": int(payload.get("hourly_retries_done") or 0),
        "next_check_at": payload.get("next_check_at") or "",
        "last_check_at": payload.get("last_check_at") or "",
        "message": (
            "Google Blogger API 쓰기가 정상입니다."
            if write_ok is True
            else "Google Blogger API 쓰기가 아직 막혀 있습니다."
            if write_ok is False
            else "Google Blogger API 쓰기 상태를 아직 확인하지 않았습니다."
        ),
        "balloon_text": "Google Blogger API 쓰기가 72시간 이상 막혀 있습니다. 클릭하면 다시 확인합니다.",
    }


def _worker_loop() -> None:
    while True:
        try:
            tick_blogger_write_health()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Blogger write-health tick skipped: %s", exc)
        time.sleep(WORKER_SLEEP_SECONDS)


def start_blogger_write_health_worker() -> None:
    """Start a local background checker. Vercel relies on request/cron ticks instead."""
    global _WORKER_STARTED
    if IS_VERCEL or _WORKER_STARTED:
        return
    _WORKER_STARTED = True
    thread = threading.Thread(target=_worker_loop, name="blogger-write-health", daemon=True)
    thread.start()
