"""Unit and FastAPI integration tests for Instagram, Google Blogger API v3, Telegra.ph API, PNG->JPEG host, and Dry-Run API."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.config import Settings
from src.publishers.base import PublishRequest
from src.publishers.blog_publisher import BlogPublisher
from src.publishers.image_host import PublicImageHost, convert_png_to_instagram_jpeg
from src.publishers.instagram_publisher import InstagramPublisher
from src.publishers.manager import PublishManager
from src.publishers.telegraph_publisher import TelegraphPublisher
from src.web_app import app


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "gemini_api_key": "test-gemini",
        "gemini_text_model": "gemini-3.5-flash-lite",
        "gemini_text_fallback_models": ("gemini-4-hydrogen",),
        "gemini_image_model": "gemini-3.1-flash-image",
        "gemini_image_fallback_model": "gemini-2.5-flash-image",
        "notion_api_key": "test-notion",
        "notion_page_id": "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        "notion_version": "2026-12-01",
        "publish_dry_run": True,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _create_sample_png(target_path: Path, size: tuple[int, int] = (1600, 900)) -> Path:
    img = Image.new("RGBA", size, (32, 64, 128, 240))
    img.save(target_path, format="PNG")
    return target_path


class FakeHttpResponse:
    """Lightweight mock response matching requests.Response interface."""

    def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


def test_png_to_jpeg_conversion_and_aspect_ratio_guard(tmp_path: Path) -> None:
    valid_png = _create_sample_png(tmp_path / "hero_16_9.png", size=(1600, 900))
    asset = convert_png_to_instagram_jpeg(valid_png, quality=90, validate_ig_ratio=True)
    try:
        assert asset.jpeg_path.exists()
        assert asset.jpeg_path.suffix == ".jpg"
        assert asset.size_bytes <= 8 * 1024 * 1024
        assert 0.8 <= asset.aspect_ratio <= 1.91
        with Image.open(asset.jpeg_path) as converted:
            assert converted.format == "JPEG"
            assert converted.mode == "RGB"
    finally:
        asset.cleanup()
    assert not asset.jpeg_path.exists()

    invalid_wide = _create_sample_png(tmp_path / "too_wide.png", size=(2800, 800))
    with pytest.raises(ValueError, match="aspect ratio"):
        convert_png_to_instagram_jpeg(invalid_wide, validate_ig_ratio=True)


def test_telegraph_publisher_280_guard_and_live_mock(tmp_path: Path) -> None:
    hero_png = _create_sample_png(tmp_path / "hero.png")
    settings = _make_settings(
        image_host_provider="imgbb",
        imgbb_api_key="dummy_imgbb",
        telegraph_access_token="dummy_telegraph_token",
    )

    class FakeSession:
        def post(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            if "api.imgbb.com" in url:
                return FakeHttpResponse(200, {"data": {"url": "https://i.ibb.co/demo/hero.jpg"}})
            if url.endswith("/createPage"):
                assert "hero.jpg" in kwargs["data"]["content"]
                return FakeHttpResponse(
                    200,
                    {"ok": True, "result": {"path": "AI-Brief-12-24", "url": "https://telegra.ph/AI-Brief-12-24"}},
                )
            raise AssertionError(url)

    fake_session = FakeSession()
    host = PublicImageHost(settings, session=fake_session)  # type: ignore[arg-type]
    publisher = TelegraphPublisher(settings, image_host=host, session=fake_session)  # type: ignore[arg-type]

    overlong_res = publisher.publish(
        PublishRequest(platform="telegraph", text="A" * 285, image_path=str(hero_png), dry_run=False)
    )
    assert overlong_res.success is False
    assert "280" in overlong_res.error

    ok_res = publisher.publish(
        PublishRequest(
            platform="telegraph",
            title="2026 AI 에이전트 브리핑",
            text="2026년 AI 에이전트가 바꾸는 직장인의 하루 요약! #AI에이전트 #스마트워크",
            image_path=str(hero_png),
            dry_run=False,
        )
    )
    assert ok_res.success is True
    assert ok_res.published_url == "https://telegra.ph/AI-Brief-12-24"


def test_instagram_publisher_three_step_graph_flow(tmp_path: Path) -> None:
    hero_png = _create_sample_png(tmp_path / "hero.png")
    settings = _make_settings(
        image_host_provider="imgbb",
        imgbb_api_key="dummy_imgbb_key",
        ig_user_id="17841400000000",
        ig_access_token="dummy_ig_token",
    )
    poll_counter = {"count": 0}

    class FakeSession:
        def post(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            if "api.imgbb.com" in url:
                return FakeHttpResponse(200, {"data": {"url": "https://i.ibb.co/demo/hero.jpg"}})
            if url.endswith("/media"):
                return FakeHttpResponse(200, {"id": "container_123"})
            if url.endswith("/media_publish"):
                return FakeHttpResponse(200, {"id": "ig_media_999"})
            raise AssertionError(url)

        def get(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            if url.endswith("/container_123"):
                poll_counter["count"] += 1
                status = "IN_PROGRESS" if poll_counter["count"] == 1 else "FINISHED"
                return FakeHttpResponse(200, {"status_code": status})
            if url.endswith("/ig_media_999"):
                return FakeHttpResponse(200, {"permalink": "https://www.instagram.com/p/C9XYZ123/"})
            raise AssertionError(url)

    fake_session = FakeSession()
    host = PublicImageHost(settings, session=fake_session)  # type: ignore[arg-type]
    publisher = InstagramPublisher(
        settings,
        image_host=host,
        session=fake_session,  # type: ignore[arg-type]
        poll_interval_sec=0.01,
        poll_timeout_sec=2.0,
    )
    res = publisher.publish(
        PublishRequest(
            platform="instagram",
            text="인스타그램 자동 발행 캡션 테스트 ✨\n\n#AI에이전트 #직장인",
            image_path=str(hero_png),
            dry_run=False,
        )
    )
    assert res.success is True
    assert res.published_url == "https://www.instagram.com/p/C9XYZ123/"
    assert poll_counter["count"] == 2


def test_google_blogger_v3_publisher_mock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.publishers.blog_publisher.insert_block_reason", lambda: None)
    hero_png = _create_sample_png(tmp_path / "hero.png")
    blogger_settings = _make_settings(
        image_host_provider="imgbb",
        imgbb_api_key="dummy_imgbb",
        blogger_client_id="cid.apps.googleusercontent.com",
        blogger_client_secret="csec",
        blogger_refresh_token="rtok",
        blogger_blog_id="8899001122",
    )

    class FakeBloggerSession:
        def post(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            if "api.imgbb.com" in url:
                return FakeHttpResponse(200, {"data": {"url": "https://i.ibb.co/demo/hero.jpg"}})
            if "oauth2.googleapis.com/token" in url:
                return FakeHttpResponse(200, {"access_token": "ya29_mock_access"})
            if "/blogger/v3/blogs/8899001122/posts/" in url:
                payload = kwargs["json"]
                assert "<h2>" in payload["content"]
                assert "https://i.ibb.co/demo/hero.jpg" in payload["content"]
                assert kwargs["params"]["isDraft"] == "false"
                return FakeHttpResponse(
                    200,
                    {"id": "post_555", "url": "https://omnipost-demo.blogspot.com/2026/12/ai-workday.html"},
                )
            raise AssertionError(url)

    sess = FakeBloggerSession()
    host = PublicImageHost(blogger_settings, session=sess)  # type: ignore[arg-type]
    pub = BlogPublisher(blogger_settings, image_host=host, session=sess)  # type: ignore[arg-type]
    res = pub.publish(
        PublishRequest(
            platform="blog",
            title="2026 AI 에이전트 칼럼",
            body="도입 문단입니다.\n\n## 첫 번째 소제목\n본문 내용입니다. #AI에이전트",
            image_path=str(hero_png),
            dry_run=False,
            blog_status="publish",
        )
    )
    assert res.success is True
    assert res.published_url == "https://omnipost-demo.blogspot.com/2026/12/ai-workday.html"


def test_google_blogger_live_publish_skips_insert_while_restricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.publishers.blog_publisher.insert_block_reason",
        lambda: "Google Blogger가 새 글 작성(posts.insert)만 일시 제한했습니다.",
    )
    blogger_settings = _make_settings(
        blogger_client_id="cid.apps.googleusercontent.com",
        blogger_client_secret="csec",
        blogger_refresh_token="rtok",
        blogger_blog_id="8899001122",
    )

    class BoomSession:
        def post(self, url: str, **kwargs: Any) -> Any:
            raise AssertionError(f"restricted publish must not call Blogger API: {url}")

    pub = BlogPublisher(blogger_settings, session=BoomSession())  # type: ignore[arg-type]
    res = pub.publish(
        PublishRequest(
            platform="blog",
            title="오늘 글 재배포 금지",
            body="도입 문단입니다.\n\n## 첫 번째 소제목\n본문 내용입니다.",
            dry_run=False,
            blog_status="publish",
            attach_image=False,
        )
    )
    assert res.success is False
    assert "posts.insert" in (res.error or "")


def test_manager_notion_callback_and_fastapi_dry_run_endpoints(tmp_path: Path) -> None:
    hero_png = _create_sample_png(tmp_path / "hero.png")
    synced_calls: list[tuple[str, str, str]] = []

    class FakeNotion:
        def update_row_publish_status(self, *, row_page_id: str, publish_status: str, published_url: str = "") -> bool:
            synced_calls.append((row_page_id, publish_status, published_url))
            return True

    tg_settings = _make_settings(telegraph_access_token="dummy_tg_tok")
    manager = PublishManager(settings=tg_settings, notion_service=FakeNotion())  # type: ignore[arg-type]

    class FakeTgSession:
        def post(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            return FakeHttpResponse(
                200,
                {"ok": True, "result": {"path": "Omni-12-24", "url": "https://telegra.ph/Omni-12-24"}},
            )

    manager.publishers["telegraph"].session = FakeTgSession()  # type: ignore[attr-defined]
    live_results = asyncio.run(
        manager.publish_platforms(
            [
                PublishRequest(
                    platform="telegraph",
                    title="브리핑 제목",
                    text="핵심 브리핑 텍스트 #AI #자동화",
                    image_path=str(hero_png),
                    dry_run=False,
                    attach_image=False,
                    notion_row_id="row_tg_123",
                )
            ]
        )
    )
    assert live_results[0].success is True
    assert live_results[0].notion_synced is True
    assert synced_calls == [("row_tg_123", "발행완료", "https://telegra.ph/Omni-12-24")]

    client = TestClient(app)
    status_resp = client.get("/api/publishers/status")
    assert status_resp.status_code == 200
    assert set(status_resp.json()["platforms"].keys()) == {"instagram", "blog", "telegraph"}

    pub_resp = client.post(
        "/api/publish",
        json={
            "platforms": ["instagram", "blog", "telegraph"],
            "contents": {
                "instagram": "인스타그램 모의 발행 테스트 캡션입니다 ✨\n\n#AI에이전트 #직장인",
                "blog": {
                    "title": "2026년 AI 에이전트가 바꾸는 직장인의 하루",
                    "body": "도입부입니다.\n\n## 소제목 1\n본문 1\n\n## 소제목 2\n본문 2\n\n## 소제목 3\n본문 3",
                },
                "telegraph": {
                    "title": "2026 AI 핵심 브리핑",
                    "text": "2026년 AI 에이전트가 바꾸는 직장인의 하루 핵심 요약! #AI에이전트 #스마트워크",
                },
            },
            "image_path": str(hero_png),
            "dry_run": True,
            "blog_status": "publish",
            "attach_image": True,
            "notion_row_ids": {},
        },
    )
    assert pub_resp.status_code == 200
    pub_data = pub_resp.json()
    assert pub_data["overall_success"] is True
    assert len(pub_data["results"]) == 3
    assert all(item["success"] is True and item["dry_run"] is True for item in pub_data["results"])


def test_notion_console_bridge_and_user_notes_prompt() -> None:
    from src.notion_console import NotionConsoleService, TOPIC_PLACEHOLDER
    from src.prompts import build_v3_final_prompt, build_visual_prompt_generator_instruction

    p = build_v3_final_prompt("테스트 주제", user_notes="내가 직접 경험한 회의록 자동화 사례")
    assert "작성자 핵심 생각" in p
    assert "내가 직접 경험한 회의록 자동화 사례" in p

    vp = build_visual_prompt_generator_instruction("테스트 주제", user_notes="홀로그램 오피스")
    assert "홀로그램 오피스" in vp

    assert NotionConsoleService._clean_placeholder_text(f"{TOPIC_PLACEHOLDER} 실제 입력한 주제") == "실제 입력한 주제"

    client = TestClient(app)
    bridge_resp = client.get("/notion-console?action=publish")
    assert bridge_resp.status_code == 200
    assert "OmniPost × Notion 고정 메뉴 연동" in bridge_resp.text
    drafts_resp = client.get("/api/notion-console/drafts")
    assert drafts_resp.status_code == 200
    assert "drafts" in drafts_resp.json()

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "My OmniPosting" in index_resp.text
    assert "deskGenerateBtn" in index_resp.text
    assert "deskPublishAllBtn" in index_resp.text

    desk_pub_resp = client.post(
        "/api/desk/publish",
        json={
            "topic": "웹 데스크 모의 배포 테스트",
            "user_notes": "핵심 메모",
            "blog_title": "구글 블로그 데스크 제목",
            "blog_body": "도입부\n\n## 소제목 1\n내용 1\n\n## 소제목 2\n내용 2\n\n## 소제목 3\n내용 3",
            "instagram_text": "인스타 데스크 캡션 테스트 ✨\n\n#AI에이전트 #직장인",
            "telegraph_title": "브리핑 헤드라인",
            "telegraph_text": "핵심 요약 280자 이내 브리핑 #AI에이전트 #자동화",
            "platforms": ["blog", "instagram", "telegraph"],
            "dry_run": True,
            "sync_notion": False,
        },
    )
    assert desk_pub_resp.status_code == 200
    desk_data = desk_pub_resp.json()["data"]
    assert desk_data["overall_success"] is True
    assert len(desk_data["results"]) == 3


def test_instagram_api_blocked_error_is_actionable(tmp_path: Path) -> None:
    hero_png = _create_sample_png(tmp_path / "hero.png")
    settings = _make_settings(
        image_host_provider="imgbb",
        imgbb_api_key="dummy_imgbb_key",
        ig_user_id="17841400000000",
        ig_access_token="dummy_ig_token",
    )

    class FakeSession:
        def post(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            if "api.imgbb.com" in url:
                return FakeHttpResponse(200, {"data": {"url": "https://i.ibb.co/demo/hero.jpg"}})
            if url.endswith("/media"):
                return FakeHttpResponse(
                    400,
                    {
                        "error": {
                            "message": "API access blocked.",
                            "type": "OAuthException",
                            "code": 200,
                            "error_subcode": 5258005,
                        }
                    },
                )
            raise AssertionError(url)

        def get(self, url: str, **kwargs: Any) -> FakeHttpResponse:
            return FakeHttpResponse(
                400,
                {
                    "error": {
                        "message": "API access blocked.",
                        "type": "OAuthException",
                        "code": 200,
                        "error_subcode": 5258005,
                    }
                },
            )

    fake_session = FakeSession()
    host = PublicImageHost(settings, session=fake_session)  # type: ignore[arg-type]
    publisher = InstagramPublisher(settings, image_host=host, session=fake_session)  # type: ignore[arg-type]
    probe = publisher.probe_api_access()
    assert probe["api_ok"] is False
    assert probe["api_blocked"] is True
    assert "developers.facebook.com" in probe["api_error"]

    res = publisher.publish(
        PublishRequest(
            platform="instagram",
            text="인스타그램 차단 오류 안내 테스트 캡션입니다.",
            image_path=str(hero_png),
            dry_run=False,
        )
    )
    assert res.success is False
    assert "API 접근을 차단" in res.error
    assert "developers.facebook.com" in res.error
