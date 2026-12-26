"""Hourly Unsplash usage guard that stays below the free Demo API limits."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from src.config import RUNTIME_DIR

logger = logging.getLogger(__name__)

UNSPLASH_QUOTA_PATH = RUNTIME_DIR / ".unsplash_quota.json"
WINDOW_SECONDS = 3600
# User cap: fewer than 45 photos per hour.
MAX_PHOTOS_PER_HOUR = 44
# Unsplash Demo apps are limited to 50 api.unsplash.com requests/hour.
# Each photo uses a search request plus a download-tracking request.
MAX_API_REQUESTS_PER_HOUR = 45
REQUESTS_PER_PHOTO = 2


def _max_photos_per_hour() -> int:
    raw = os.getenv("UNSPLASH_MAX_PHOTOS_PER_HOUR", str(MAX_PHOTOS_PER_HOUR)).strip()
    try:
        return max(1, min(44, int(raw)))
    except ValueError:
        return MAX_PHOTOS_PER_HOUR


def _max_api_requests_per_hour() -> int:
    raw = os.getenv("UNSPLASH_MAX_API_REQUESTS_PER_HOUR", str(MAX_API_REQUESTS_PER_HOUR)).strip()
    try:
        return max(2, min(45, int(raw)))
    except ValueError:
        return MAX_API_REQUESTS_PER_HOUR

_LOCK = threading.Lock()


def unsplash_quota_snapshot(path: Path = UNSPLASH_QUOTA_PATH) -> dict[str, Any]:
    """Return remaining hourly Unsplash photo and API-request capacity."""
    with _LOCK:
        state = _load_state(path)
        photos = len(state["photo_ts"])
        requests = len(state["request_ts"])
        max_photos = _max_photos_per_hour()
        max_requests = _max_api_requests_per_hour()
        return {
            "window_seconds": WINDOW_SECONDS,
            "photos_used": photos,
            "photos_remaining": max(0, max_photos - photos),
            "max_photos_per_hour": max_photos,
            "api_requests_used": requests,
            "api_requests_remaining": max(0, max_requests - requests),
            "max_api_requests_per_hour": max_requests,
            "allowed": photos < max_photos and requests + REQUESTS_PER_PHOTO <= max_requests,
        }


def can_fetch_unsplash_photo(path: Path = UNSPLASH_QUOTA_PATH) -> bool:
    """Return True only when one more Unsplash photo can be fetched safely."""
    return bool(unsplash_quota_snapshot(path)["allowed"])


def reserve_unsplash_api_request(path: Path = UNSPLASH_QUOTA_PATH) -> bool:
    """Reserve one api.unsplash.com request before it is sent."""
    with _LOCK:
        state = _load_state(path)
        max_requests = _max_api_requests_per_hour()
        if len(state["request_ts"]) >= max_requests:
            logger.warning(
                "Unsplash API hourly request cap reached (%s/%s)",
                len(state["request_ts"]),
                max_requests,
            )
            return False
        state["request_ts"].append(time.time())
        _save_state(state, path)
        return True


def record_unsplash_photo(path: Path = UNSPLASH_QUOTA_PATH) -> None:
    """Record one successfully downloaded Unsplash photo."""
    with _LOCK:
        state = _load_state(path)
        state["photo_ts"].append(time.time())
        _save_state(state, path)


def _load_state(path: Path) -> dict[str, list[float]]:
    now = time.time()
    payload: dict[str, Any] = {}
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            payload = {}
    photo_ts = [float(ts) for ts in payload.get("photo_ts") or [] if now - float(ts) < WINDOW_SECONDS]
    request_ts = [float(ts) for ts in payload.get("request_ts") or [] if now - float(ts) < WINDOW_SECONDS]
    return {"photo_ts": photo_ts, "request_ts": request_ts}


def _save_state(state: dict[str, list[float]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
