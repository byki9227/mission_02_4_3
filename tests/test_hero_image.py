"""Tests for Gemini-first hero image generation and topic photo fallbacks."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.config import Settings
from src.gemini_service import GeminiContentService
from src.photo_fallback import FallbackPhoto, build_photo_search_query, crop_to_hero_png
from src.unsplash_quota import (
    can_fetch_unsplash_photo,
    record_unsplash_photo,
    reserve_unsplash_api_request,
    unsplash_quota_snapshot,
)


def _settings() -> Settings:
    return Settings(
        gemini_api_key="dummy-test-key",
        gemini_text_model="gemini-3.5-flash-lite",
        gemini_text_fallback_models=(),
        gemini_image_model="gemini-3.1-flash-image",
        gemini_image_fallback_model="gemini-2.5-flash-image",
        notion_api_key="dummy-notion-key",
        notion_page_id="1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        notion_version="2026-12-01",
    )


def _png_bytes(color: tuple[int, int, int] = (20, 80, 140), size: tuple[int, int] = (1200, 800)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_crop_to_hero_png_is_16x9() -> None:
    cropped = crop_to_hero_png(_png_bytes(size=(1200, 800)))
    with Image.open(io.BytesIO(cropped)) as img:
        assert img.size == (1600, 900)


def test_photo_search_query_prefers_visual_prompt_keywords() -> None:
    query = build_photo_search_query(
        "동북아 중산층 AI 리터러시",
        "A Seoul office worker studies artificial intelligence dashboards beside a laptop.",
    )
    assert "office" in query
    assert "laptop" in query
    assert "professional" in query or "seoul" in query


def test_generate_hero_image_uses_gemini_when_available(tmp_path: Path, monkeypatch) -> None:
    service = GeminiContentService(_settings(), model_state_path=tmp_path / "model.json")
    gemini_png = _png_bytes(color=(12, 90, 40), size=(1600, 900))

    monkeypatch.setattr(service, "generate_text_raw", lambda *args, **kwargs: ("A bright Seoul office scene", "gemini-text"))
    monkeypatch.setattr(service, "_invoke_image_model", lambda model, prompt: gemini_png)

    def _should_not_fetch(**_kwargs):
        raise AssertionError("Photo fallback should not run when Gemini image generation succeeds")

    monkeypatch.setattr("src.gemini_service.fetch_topic_photo", _should_not_fetch)
    result = service.generate_hero_image("동북아 중산층 AI 리터러시")
    assert result.model_used == "gemini-3.1-flash-image"
    assert result.width == 1600
    assert result.height == 900


def test_generate_hero_image_falls_back_to_fresh_topic_photo(tmp_path: Path, monkeypatch) -> None:
    service = GeminiContentService(_settings(), model_state_path=tmp_path / "model.json")
    fallback_png = _png_bytes(color=(180, 90, 40), size=(1600, 900))

    monkeypatch.setattr(service, "generate_text_raw", lambda *args, **kwargs: ("Tokyo commuters with AI tools", "gemini-text"))

    def _quota_exhausted(model: str, prompt: str) -> bytes:
        raise RuntimeError("429 RESOURCE_EXHAUSTED. limit: 0")

    monkeypatch.setattr(service, "_invoke_image_model", _quota_exhausted)
    monkeypatch.setattr(
        "src.gemini_service.fetch_topic_photo",
        lambda **kwargs: FallbackPhoto(
            png_bytes=fallback_png,
            source="unsplash",
            query="tokyo commuters",
            attribution="Photo: Ada / Unsplash",
            photo_id="abc",
        ),
    )

    result = service.generate_hero_image("동북아 중산층 AI 리터러시")
    assert result.model_used == "unsplash-photo-fallback"
    assert result.attribution.startswith("Photo: Ada")
    assert result.png_bytes != fallback_png or result.width == 1600


def test_unsplash_hourly_quota_blocks_before_45_photos(tmp_path: Path) -> None:
    quota_path = tmp_path / ".unsplash_quota.json"
    for _ in range(44):
        assert reserve_unsplash_api_request(quota_path) is True
        record_unsplash_photo(quota_path)
    snap = unsplash_quota_snapshot(quota_path)
    assert snap["photos_used"] == 44
    assert snap["photos_remaining"] == 0
    assert can_fetch_unsplash_photo(quota_path) is False
    assert reserve_unsplash_api_request(quota_path) is True
    assert reserve_unsplash_api_request(quota_path) is False
