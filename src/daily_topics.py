"""Daily AI topic suggestions with same-day cache and deterministic fallback."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.config import RUNTIME_DIR, Settings
from src.gemini_service import GeminiContentService

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
DAILY_TOPICS_PATH = RUNTIME_DIR / ".daily_ai_topics.json"

FALLBACK_TOPICS: tuple[str, ...] = (
    "생성형 AI가 바꾸는 2027년 직장과 교육의 새로운 기준",
    "국가별 AI 반도체·데이터 격차가 산업 경쟁력에 미치는 영향",
    "AI 투자 과열 이후에도 남는 기술과 우리가 준비할 역량",
)


def _today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def _read_cache(path: Path = DAILY_TOPICS_PATH) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_cache(payload: dict[str, Any], path: Path = DAILY_TOPICS_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _normalize_topics(raw_topics: list[Any]) -> list[str]:
    cleaned: list[str] = []
    for item in raw_topics:
        topic = str(item or "").strip()
        if topic and topic not in cleaned:
            cleaned.append(topic[:120])
        if len(cleaned) == 3:
            break
    return cleaned


def _fallback_topics_for_day(day: str) -> list[str]:
    offset = sum(ord(ch) for ch in day) % len(FALLBACK_TOPICS)
    rotated = list(FALLBACK_TOPICS[offset:] + FALLBACK_TOPICS[:offset])
    extras = [
        f"{day} AI 산업에서 놓치기 쉬운 리스크와 기회",
        "개인이 지금부터 준비할 AI 리터러시와 실무 루틴",
        "AI 서비스 확산 이후 신뢰·보안·저작권 쟁점",
    ]
    return _normalize_topics(rotated + extras)[:3]


def _parse_topics_json(raw: str) -> list[str]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return []
        payload = json.loads(text[start : end + 1])
    if isinstance(payload, dict):
        return _normalize_topics(list(payload.get("topics") or []))
    if isinstance(payload, list):
        return _normalize_topics(payload)
    return []


def get_daily_ai_topics(settings: Settings, *, force_refresh: bool = False) -> dict[str, Any]:
    """Return 3 AI-related topic suggestions for today (KST), cached for the calendar day."""
    day = _today_kst()
    cached = _read_cache()
    if (
        not force_refresh
        and cached.get("date") == day
        and isinstance(cached.get("topics"), list)
        and len(cached.get("topics") or []) == 3
    ):
        return {
            "date": day,
            "topics": list(cached["topics"]),
            "source": cached.get("source") or "cache",
            "cached": True,
        }

    topics: list[str] = []
    source = "fallback"
    try:
        gemini = GeminiContentService(settings)
        prompt = (
            f"오늘은 {day} (한국 시간)입니다. AI 산업·기술·사회 변화와 관련된 "
            "한국어 콘텐츠 주제 3개를 제안하세요. 서로 겹치지 않게, 블로그·인스타그램·짧은 브리핑에 "
            "모두 쓸 수 있는 구체적인 문장으로 작성하세요. "
            'JSON만 반환하세요: {"topics":["주제1","주제2","주제3"]}'
        )
        raw, model_used = gemini.generate_text_raw(prompt, json_mode=True, temperature=0.8)
        topics = _parse_topics_json(raw)
        if len(topics) == 3:
            source = f"gemini:{model_used}"
    except Exception as exc:  # noqa: BLE001
        logger.warning("Daily AI topic generation fell back to defaults: %s", exc)

    if len(topics) < 3:
        topics = _fallback_topics_for_day(day)
        source = "fallback"

    payload = {
        "date": day,
        "topics": topics,
        "source": source,
        "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
    }
    try:
        _write_cache(payload)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Daily topic cache write skipped: %s", exc)
    return {**payload, "cached": False}
