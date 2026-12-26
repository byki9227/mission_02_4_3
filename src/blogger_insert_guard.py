"""Guard Google Blogger posts.insert calls during the API write-only anti-spam cooldown."""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.config import RUNTIME_DIR

KST = timezone(timedelta(hours=9))
GUARD_STATE_PATH = RUNTIME_DIR / ".blogger_insert_guard.json"
INSERT_COOLDOWN_DAYS = 7
MAX_INSERTS_PER_DAY = 2
# Confirmed posts.insert 403 on 2026-12-26. Keep API inserts paused on local and Vercel
# even when the runtime JSON file is missing, until this floor expires or a later success is recorded.
DEFAULT_INSERT_BLOCKED_UNTIL = "2027-01-02T16:29:56+09:00"

_LOCK = threading.Lock()

INSERT_BLOCK_MESSAGE = (
    "Google Blogger가 새 글 작성(posts.insert)만 일시 제한했습니다. "
    "읽기와 기존 글 수정은 정상이며, 새 블로그에 짧은 시간 동안 여러 글을 올리거나 "
    "쓰기 확인을 반복하면 이 제한이 이어질 수 있습니다. "
    f"제한이 풀릴 때까지 {INSERT_COOLDOWN_DAYS}일 동안 새 글 API 호출을 멈춥니다."
)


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


def is_insert_restriction_error(detail: str | None) -> bool:
    """Return True when Blogger blocked new-post creation with the write-only 403."""
    text = (detail or "").lower()
    return (
        "caller does not have permission" in text
        or "permission_denied" in text
        or "posts.insert" in text
        or text.strip() in {"403", "insert_restricted"}
    )


def _default_state() -> dict[str, Any]:
    return {
        "blocked_until": "",
        "last_block_at": "",
        "last_block_error": "",
        "insert_day": "",
        "inserts_today": 0,
        "last_success_at": "",
    }


def _read_state(path: Path = GUARD_STATE_PATH) -> dict[str, Any]:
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


def _write_state(state: dict[str, Any], path: Path = GUARD_STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def record_insert_restriction(
    error: str,
    *,
    now: datetime | None = None,
    path: Path = GUARD_STATE_PATH,
    cooldown_days: int = INSERT_COOLDOWN_DAYS,
) -> dict[str, Any]:
    """Remember a posts.insert 403 and start the cooldown window."""
    current = now or _now_kst()
    with _LOCK:
        state = _read_state(path)
        state["last_block_at"] = _iso(current)
        state["last_block_error"] = (error or INSERT_BLOCK_MESSAGE)[:240]
        state["blocked_until"] = _iso(current + timedelta(days=max(1, cooldown_days)))
        _write_state(state, path)
        return dict(state)


def clear_insert_restriction(*, path: Path = GUARD_STATE_PATH) -> dict[str, Any]:
    """Clear the insert cooldown after a successful write without counting a publish."""
    with _LOCK:
        state = _read_state(path)
        state["blocked_until"] = ""
        state["last_block_error"] = ""
        _write_state(state, path)
        return dict(state)


def record_insert_success(*, now: datetime | None = None, path: Path = GUARD_STATE_PATH) -> dict[str, Any]:
    """Clear the insert restriction and count today's successful posts.insert calls."""
    current = now or _now_kst()
    today = current.date().isoformat()
    with _LOCK:
        state = _read_state(path)
        if str(state.get("insert_day") or "") != today:
            state["insert_day"] = today
            state["inserts_today"] = 0
        state["inserts_today"] = int(state.get("inserts_today") or 0) + 1
        state["blocked_until"] = ""
        state["last_block_error"] = ""
        state["last_success_at"] = _iso(current)
        _write_state(state, path)
        return dict(state)


def _default_blocked_until() -> datetime | None:
    raw = os.getenv("BLOGGER_INSERT_BLOCKED_UNTIL", DEFAULT_INSERT_BLOCKED_UNTIL).strip()
    if raw.lower() in {"", "0", "off", "false", "none"}:
        return None
    return _parse_iso(raw)


def _success_clears_default_floor(state: dict[str, Any], default_until: datetime | None) -> bool:
    success = _parse_iso(str(state.get("last_success_at") or ""))
    return bool(success and default_until and success >= default_until)


def effective_blocked_until(*, path: Path = GUARD_STATE_PATH) -> datetime | None:
    """Return the later of the persisted cooldown and the built-in restriction floor."""
    state = _read_state(path)
    until = _parse_iso(str(state.get("blocked_until") or ""))
    default_until = _default_blocked_until()
    use_default = path.resolve() == GUARD_STATE_PATH.resolve()
    if use_default and default_until and not _success_clears_default_floor(state, default_until):
        if until is None or default_until > until:
            until = default_until
    return until


def insert_cooldown_active(*, now: datetime | None = None, path: Path = GUARD_STATE_PATH) -> bool:
    current = now or _now_kst()
    until = effective_blocked_until(path=path)
    return bool(until and current < until)


def daily_insert_limit_reached(*, now: datetime | None = None, path: Path = GUARD_STATE_PATH) -> bool:
    current = now or _now_kst()
    state = _read_state(path)
    if str(state.get("insert_day") or "") != current.date().isoformat():
        return False
    return int(state.get("inserts_today") or 0) >= MAX_INSERTS_PER_DAY


def insert_block_reason(*, now: datetime | None = None, path: Path = GUARD_STATE_PATH) -> str | None:
    """Return a user-facing reason when a new posts.insert call must be skipped."""
    current = now or _now_kst()
    state = _read_state(path)
    until = effective_blocked_until(path=path)
    if until and current < until:
        return (
            f"{INSERT_BLOCK_MESSAGE} "
            f"다음 재확인 가능 시각: {until.strftime('%Y-%m-%d %H:%M')} KST"
        )
    if daily_insert_limit_reached(now=current, path=path):
        return (
            f"Google Blogger 새 글 API는 하루 {MAX_INSERTS_PER_DAY}건까지로 제한되어 있습니다. "
            "제한이 풀린 뒤에도 낮은 빈도로만 발행합니다."
        )
    return None


def insert_guard_snapshot(*, now: datetime | None = None, path: Path = GUARD_STATE_PATH) -> dict[str, Any]:
    current = now or _now_kst()
    state = _read_state(path)
    until_dt = effective_blocked_until(path=path)
    until = _iso(until_dt) if until_dt else str(state.get("blocked_until") or "")
    return {
        "cooldown_active": insert_cooldown_active(now=current, path=path),
        "blocked_until": until,
        "last_block_at": state.get("last_block_at") or "",
        "inserts_today": int(state.get("inserts_today") or 0)
        if str(state.get("insert_day") or "") == current.date().isoformat()
        else 0,
        "max_inserts_per_day": MAX_INSERTS_PER_DAY,
        "message": insert_block_reason(now=current, path=path) or "",
    }
