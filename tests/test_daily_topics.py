"""Tests for daily AI topic suggestion fallback and cache shape."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.daily_topics import _fallback_topics_for_day, _normalize_topics, _parse_topics_json


def test_parse_and_normalize_daily_topics() -> None:
    parsed = _parse_topics_json('{"topics":["AI 투자 리스크","국가 AI 격차","AI 없는 일상은 가능한가"]}')
    assert parsed == ["AI 투자 리스크", "국가 AI 격차", "AI 없는 일상은 가능한가"]
    assert _normalize_topics(["A", "A", "B", "", "C", "D"]) == ["A", "B", "C"]


def test_fallback_daily_topics_are_three_unique_items() -> None:
    topics = _fallback_topics_for_day("2026-12-24")
    assert len(topics) == 3
    assert len(set(topics)) == 3
