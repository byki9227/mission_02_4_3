"""Tests for public URL pinning and Notion console state rediscovery."""

from __future__ import annotations

import sys
from pathlib import Path
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.config import Settings, get_blogger_redirect_uri, get_public_base_url
from src.notion_console import CONSOLE_DB_TITLE, NotionConsoleService
from src.notion_service import NotionService


def _clear_url_env(monkeypatch) -> None:
    for key in ("PUBLIC_BASE_URL", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL", "BLOGGER_REDIRECT_URI"):
        monkeypatch.delenv(key, raising=False)


def test_public_base_url_prefers_explicit_pin(monkeypatch) -> None:
    _clear_url_env(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://omnipost-wheat.vercel.app/")
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "omnipost-wheat.vercel.app")
    monkeypatch.setenv("VERCEL_URL", "omnipost-unique-deploy.vercel.app")
    assert get_public_base_url() == "https://omnipost-wheat.vercel.app"
    assert get_blogger_redirect_uri() == "https://omnipost-wheat.vercel.app/api/blogger/oauth/callback"


def test_public_base_url_uses_production_domain_before_unique_deploy_host(monkeypatch) -> None:
    _clear_url_env(monkeypatch)
    monkeypatch.setenv("VERCEL_PROJECT_PRODUCTION_URL", "omnipost-wheat.vercel.app")
    monkeypatch.setenv("VERCEL_URL", "omnipost-unique-deploy.vercel.app")
    assert get_public_base_url() == "https://omnipost-wheat.vercel.app"


def test_blogger_redirect_uri_explicit_override(monkeypatch) -> None:
    _clear_url_env(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://omnipost-wheat.vercel.app")
    monkeypatch.setenv("BLOGGER_REDIRECT_URI", "https://omnipost-wheat.vercel.app/api/blogger/oauth/callback")
    assert get_blogger_redirect_uri() == "https://omnipost-wheat.vercel.app/api/blogger/oauth/callback"


def _heading(block_id: str, text: str) -> dict:
    return {"id": block_id, "type": "heading_2", "heading_2": {"rich_text": [{"plain_text": text}]}}


def _callout(block_id: str, text: str) -> dict:
    return {"id": block_id, "type": "callout", "callout": {"rich_text": [{"plain_text": text}]}}


def _divider(block_id: str) -> dict:
    return {"id": block_id, "type": "divider", "divider": {}}


def _database(block_id: str) -> dict:
    return {"id": block_id, "type": "child_database", "child_database": {"title": CONSOLE_DB_TITLE}}


def _console_children(prefix: str) -> list[dict]:
    return [
        _heading(f"{prefix}-h1", "🎛️ 데일리 콘텐츠 작성 & 3개 블로그 원클릭 배포 데스크"),
        _callout(f"{prefix}-status", "🟢 준비 완료"),
        _callout(f"{prefix}-topic", "✏️ [1단계] 오늘의 주제 입력창"),
        _callout(f"{prefix}-notes", "💭 [1단계] 나의 생각"),
        _callout(f"{prefix}-menu1", "AI 작성 메뉴"),
        _callout(f"{prefix}-image", "🖼️ [2단계] 대표 이미지"),
        _callout(f"{prefix}-blog", "📝 [2단계 · 채널 1] 구글 블로그"),
        _callout(f"{prefix}-ig", "📸 [2단계 · 채널 2] 인스타그램"),
        _callout(f"{prefix}-tg", "⚡ [2단계 · 채널 3] Telegra.ph"),
        _callout(f"{prefix}-menu2", "배포 · 보관 메뉴"),
        _divider(f"{prefix}-div"),
        _heading(f"{prefix}-hist", "📚 나의 누적 발행 · 임시저장 히스토리"),
        _database(f"{prefix}-db"),
    ]


def test_discover_console_layout_maps_existing_blocks() -> None:
    settings = Settings(
        gemini_api_key="dummy",
        gemini_text_model="gemini-3.5-flash-lite",
        gemini_text_fallback_models=(),
        gemini_image_model="gemini-3.1-flash-image",
        gemini_image_fallback_model="gemini-2.5-flash-image",
        notion_api_key="dummy",
        notion_page_id="1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        notion_version="2026-12-01",
        notion_console_page_id="440513d1-bfbb-8005-9d94-d86d18ded8e6",
    )
    service = NotionConsoleService(settings, base_url="https://omnipost-wheat.vercel.app")
    layouts = service._discover_console_layouts(_console_children("one") + _console_children("two"))
    assert len(layouts) == 2
    assert layouts[0]["status_box_id"] == "one-status"
    assert layouts[1]["console_database_id"] == "two-db"
    assert "two-status" not in layouts[0]["_block_ids"]


def test_console_service_defaults_to_public_base_url(monkeypatch) -> None:
    _clear_url_env(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://omnipost-wheat.vercel.app")
    real_settings = Settings(
        gemini_api_key="dummy",
        gemini_text_model="gemini-3.5-flash-lite",
        gemini_text_fallback_models=(),
        gemini_image_model="gemini-3.1-flash-image",
        gemini_image_fallback_model="gemini-2.5-flash-image",
        notion_api_key="dummy",
        notion_page_id="1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        notion_version="2026-12-01",
    )
    live = NotionConsoleService(real_settings)
    assert live.base_url == "https://omnipost-wheat.vercel.app"


def test_verify_existing_database_keeps_stored_id_on_rate_limit(monkeypatch) -> None:
    settings = Settings(
        gemini_api_key="dummy",
        gemini_text_model="gemini-3.5-flash-lite",
        gemini_text_fallback_models=(),
        gemini_image_model="gemini-3.1-flash-image",
        gemini_image_fallback_model="gemini-2.5-flash-image",
        notion_api_key="dummy",
        notion_page_id="1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        notion_version="2026-12-01",
    )
    svc = NotionService(settings)

    def _raise_rate_limit(*_args, **_kwargs):
        raise RuntimeError("Notion API GET /databases/abc failed (429): rate_limited")

    monkeypatch.setattr(svc, "_request", _raise_rate_limit)
    alive, ds_id = svc._verify_existing_database("abc")
    assert alive is True
    assert ds_id is None
