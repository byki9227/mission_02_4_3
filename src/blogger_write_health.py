"""Daily Google Blogger API write-health monitor with a 72-hour alert balloon."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from src.blogger_insert_guard import (
    INSERT_BLOCK_MESSAGE,
    INSERT_COOLDOWN_DAYS,
    insert_cooldown_active,
    insert_guard_snapshot,
    is_insert_restriction_error,
    record_insert_restriction,
)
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
        "next_insert_probe_at": "",
        "phase": "idle",
        "show_balloon": False,
        "balloon_dismissed_at": "",
        "alert_armed": False,
        "insert_restricted": False,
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


def probe_blogger_account() -> tuple[bool, str]:
    """Verify Blogger OAuth and admin membership without creating a post."""
    return BlogPublisher(load_settings()).probe_account_access()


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
    state["next_insert_probe_at"] = ""
    state["show_balloon"] = False
    state["alert_armed"] = False
    state["balloon_dismissed_at"] = ""
    state["insert_restricted"] = False


def _mark_insert_restricted(state: dict[str, Any], now: datetime, error: str, *, guard_path: Path) -> None:
    record_insert_restriction(error, now=now, path=guard_path)
    state["last_check_at"] = _iso(now)
    state["last_check_ok"] = False
    state["last_error"] = INSERT_BLOCK_MESSAGE
    state["insert_restricted"] = True
    if not state.get("blocked_since"):
        state["blocked_since"] = _iso(now)
    state["hourly_retries_done"] = 0
    state["daily_check_date"] = now.date().isoformat()
    state["phase"] = "insert_cooldown"
    state["next_check_at"] = _iso(_next_kst_day_start(now))
    state["next_insert_probe_at"] = _iso(now + timedelta(days=INSERT_COOLDOWN_DAYS))
    _refresh_balloon(state, now)


def _mark_failure(state: dict[str, Any], now: datetime, error: str, *, source: str, guard_path: Path) -> None:
    if is_insert_restriction_error(error):
        _mark_insert_restricted(state, now, error, guard_path=guard_path)
        return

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


def _guard_path_for(health_path: Path) -> Path:
    return health_path.parent / ".blogger_insert_guard.json"


def _insert_probe_due(state: dict[str, Any], now: datetime) -> bool:
    if not state.get("insert_restricted") and not insert_cooldown_active(now=now):
        return True
    next_insert = _parse_iso(str(state.get("next_insert_probe_at") or ""))
    if next_insert is None:
        blocked_since = _parse_iso(str(state.get("blocked_since") or "")) or now
        next_insert = blocked_since + timedelta(days=INSERT_COOLDOWN_DAYS)
    return now >= next_insert


def _due_source(state: dict[str, Any], now: datetime) -> str | None:
    next_check = _parse_iso(str(state.get("next_check_at") or ""))
    today = now.date().isoformat()
    phase = str(state.get("phase") or "idle")

    if not state.get("last_check_at"):
        return "daily"
    if phase == "insert_cooldown":
        if today != str(state.get("daily_check_date") or "") and (next_check is None or now >= next_check):
            return "insert_cooldown"
        return None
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
    account_probe: ProbeFn | None = None,
    path: Path = HEALTH_STATE_PATH,
    force: bool = False,
) -> dict[str, Any]:
    """Run a due write-health check and return the public status payload."""
    current = now or _now_kst()
    insert_runner = probe or probe_blogger_write
    account_runner = account_probe or probe_blogger_account
    with _STATE_LOCK:
        state = _read_state(path)
        guard_path = _guard_path_for(path)
        if state.get("last_check_ok") is False and is_insert_restriction_error(str(state.get("last_error") or "")):
            state["insert_restricted"] = True
            if not insert_cooldown_active(now=current, path=guard_path):
                record_insert_restriction(str(state.get("last_error") or INSERT_BLOCK_MESSAGE), now=current, path=guard_path)
            if not state.get("next_insert_probe_at"):
                started = _parse_iso(str(state.get("blocked_since") or state.get("last_check_at") or "")) or current
                state["next_insert_probe_at"] = _iso(started + timedelta(days=INSERT_COOLDOWN_DAYS))
            state["phase"] = "insert_cooldown"
            next_check = _parse_iso(str(state.get("next_check_at") or ""))
            if next_check is None or next_check < _next_kst_day_start(current):
                state["next_check_at"] = _iso(_next_kst_day_start(current))
        source = "daily" if force and not state.get("last_check_at") else _due_source(state, current)
        if force and source is None:
            source = str(state.get("phase") or "daily")
            if source in {"idle", "wait_next_day", "insert_cooldown"}:
                source = "insert_cooldown" if state.get("insert_restricted") else "daily"
        if source:
            use_insert_probe = _insert_probe_due(state, current) and not insert_cooldown_active(now=current, path=guard_path)
            if state.get("insert_restricted") and not use_insert_probe:
                ok, detail = account_runner()
                state["last_check_at"] = _iso(current)
                state["daily_check_date"] = current.date().isoformat()
                state["phase"] = "insert_cooldown"
                state["next_check_at"] = _iso(_next_kst_day_start(current))
                if ok:
                    state["last_check_ok"] = False
                    state["last_error"] = INSERT_BLOCK_MESSAGE
                else:
                    state["last_check_ok"] = False
                    state["last_error"] = (detail or "account_check_failed")[:240]
                _refresh_balloon(state, current)
            else:
                ok, detail = insert_runner()
                if ok:
                    _mark_success(state, current)
                else:
                    _mark_failure(
                        state,
                        current,
                        detail,
                        source="daily" if source == "insert_cooldown" else source,
                        guard_path=guard_path,
                    )
            _write_state(state, path)
        else:
            _refresh_balloon(state, current)
            _write_state(state, path)
        return public_blogger_write_health(state, current, path=path)


def dismiss_blogger_write_balloon(
    *,
    now: datetime | None = None,
    probe: ProbeFn | None = None,
    path: Path = HEALTH_STATE_PATH,
) -> dict[str, Any]:
    """Hide the 72-hour balloon. Insert-restricted blogs skip extra posts.insert retries."""
    current = now or _now_kst()
    with _STATE_LOCK:
        state = _read_state(path)
        state["show_balloon"] = False
        state["balloon_dismissed_at"] = _iso(current)
        if state.get("insert_restricted") or is_insert_restriction_error(str(state.get("last_error") or "")):
            state["phase"] = "insert_cooldown"
            state["next_check_at"] = _iso(_next_kst_day_start(current))
            _write_state(state, path)
            _refresh_balloon(state, current)
            _write_state(state, path)
            return public_blogger_write_health(state, current, path=path)
        state["phase"] = "post_dismiss_retry"
        state["hourly_retries_done"] = 0
        state["next_check_at"] = _iso(current)
        _write_state(state, path)
    return tick_blogger_write_health(now=current, probe=probe, path=path)


def public_blogger_write_health(
    state: dict[str, Any] | None = None,
    now: datetime | None = None,
    path: Path = HEALTH_STATE_PATH,
) -> dict[str, Any]:
    """Return UI-safe write-health fields."""
    current = now or _now_kst()
    payload = state or _read_state(path)
    hours = round(_blocked_hours(payload, current), 2)
    write_ok = payload.get("last_check_ok")
    guard = insert_guard_snapshot(now=current, path=_guard_path_for(path))
    restricted = bool(payload.get("insert_restricted") or guard.get("cooldown_active"))
    if write_ok is True:
        message = "Google Blogger API 쓰기가 정상입니다."
    elif restricted:
        message = INSERT_BLOCK_MESSAGE
    elif write_ok is False:
        message = "Google Blogger API 쓰기가 아직 막혀 있습니다."
    else:
        message = "Google Blogger API 쓰기 상태를 아직 확인하지 않았습니다."
    return {
        "ok": True,
        "write_ok": write_ok,
        "show_balloon": bool(payload.get("show_balloon")),
        "phase": payload.get("phase") or "idle",
        "blocked_hours": hours,
        "hourly_retries_done": int(payload.get("hourly_retries_done") or 0),
        "next_check_at": payload.get("next_check_at") or "",
        "next_insert_probe_at": payload.get("next_insert_probe_at") or guard.get("blocked_until") or "",
        "last_check_at": payload.get("last_check_at") or "",
        "insert_restricted": restricted,
        "message": message,
        "balloon_text": (
            "Google Blogger 새 글 API가 72시간 이상 제한되어 있습니다. 클릭하면 읽기 권한만 다시 확인합니다."
            if restricted
            else "Google Blogger API 쓰기가 72시간 이상 막혀 있습니다. 클릭하면 다시 확인합니다."
        ),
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
