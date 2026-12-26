"""FastAPI single-page web trigger and 3-channel real-time publishing API (Instagram, Google Blogger, Telegra.ph)."""

from __future__ import annotations

import base64
import html
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from src.config import (
    APP_DESCRIPTION,
    APP_NAME,
    DEFAULT_TOPIC,
    ICONS_DIR,
    IS_VERCEL,
    NOTION_STATE_PATH,
    OUTPUT_DIR,
    STATIC_DIR,
    TEMPLATES_DIR,
    VERIFIED_TEXT_MODELS,
    ensure_runtime_storage,
    load_settings,
)
from src.blogger_insert_guard import insert_guard_snapshot
from src.blogger_write_health import (
    dismiss_blogger_write_balloon,
    public_blogger_write_health,
    start_blogger_write_health_worker,
    tick_blogger_write_health,
)
from src.daily_topics import get_daily_ai_topics
from src.notion_console import CONSOLE_HERO_PATH, NotionConsoleService
from src.pipeline import ContentAutomationPipeline
from src.unsplash_quota import unsplash_quota_snapshot
from src.publishers import (
    PublishManager,
    PublishRequest,
    build_blogger_oauth_authorize_url,
    exchange_blogger_auth_code,
)

KST = timezone(timedelta(hours=9))

app = FastAPI(
    title=APP_NAME,
    version="3.2.0",
    description=APP_DESCRIPTION,
)

_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_ICON_MEDIA_TYPES = {
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
    ".json": "application/manifest+json",
    ".js": "application/javascript",
}
ensure_runtime_storage()


def _safe_child_file(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    if root.resolve() not in target.parents and target != root.resolve():
        raise HTTPException(status_code=404, detail="File not found")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return target


def _file_response(path: Path, media_type: str, cache: str = "public, max-age=86400") -> FileResponse:
    if not path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": cache})


@app.on_event("startup")
def _start_runtime_workers() -> None:
    start_blogger_write_health_worker()


class PipelineRunRequest(BaseModel):
    """Payload submitted from the Web Form generation trigger."""

    topic: str = Field(default=DEFAULT_TOPIC, min_length=2, max_length=200)
    enable_ab_test: bool = Field(default=True)
    auto_publish: bool = Field(default=False)


class BlogPublishContent(BaseModel):
    """Editable Google Blogger title and markdown body."""

    title: str = ""
    body: str = ""


class TelegraphPublishContent(BaseModel):
    """Editable Telegra.ph title and <=280-char micro-briefing body."""

    title: str = ""
    text: str = ""


class PublishContentsPayload(BaseModel):
    """Per-channel editable contents submitted from the UI."""

    instagram: str = ""
    blog: BlogPublishContent = Field(default_factory=BlogPublishContent)
    telegraph: TelegraphPublishContent | str = Field(default_factory=TelegraphPublishContent)


class MultiPlatformPublishRequest(BaseModel):
    """Request body for POST /api/publish."""

    platforms: list[str] = Field(min_length=1)
    contents: PublishContentsPayload
    image_path: str = "결과물/대표이미지.png"
    dry_run: bool = True
    blog_status: str = "publish"
    attach_image: bool = True
    notion_row_ids: dict[str, str] = Field(default_factory=dict)


@app.get("/", response_class=HTMLResponse)
def serve_index() -> HTMLResponse:
    """Serve the responsive single-page HTML web form and 3-channel publishing studio UI."""
    index_file = TEMPLATES_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=500, detail="templates/index.html not found")
    return HTMLResponse(content=index_file.read_text(encoding="utf-8"))


@app.get("/manifest.webmanifest")
@app.get("/manifest.json")
def serve_web_manifest() -> FileResponse:
    """Serve the PWA manifest used by Android, iOS, and desktop install prompts."""
    return _file_response(STATIC_DIR / "manifest.webmanifest", "application/manifest+json", "no-cache")


@app.get("/sw.js")
def serve_service_worker() -> FileResponse:
    """Serve the install service worker from the site root so it can control the whole app."""
    path = STATIC_DIR / "sw.js"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Service worker not found")
    return FileResponse(
        path,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/favicon.ico")
def serve_favicon() -> FileResponse:
    """Serve the desktop browser tab and shortcut icon."""
    return _file_response(ICONS_DIR / "desktop" / "favicon.ico", "image/x-icon")


@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
def serve_apple_touch_icon() -> FileResponse:
    """Serve the default iOS home-screen icon."""
    return _file_response(ICONS_DIR / "ios" / "apple-touch-icon.png", "image/png")


@app.get("/icons/{platform}/{filename}")
def serve_install_icon(platform: str, filename: str) -> FileResponse:
    """Serve generated install icons for Android, iOS, and desktop."""
    if platform not in {"android", "ios", "desktop", "master"}:
        raise HTTPException(status_code=404, detail="Icon set not found")
    path = _safe_child_file(ICONS_DIR / platform, filename)
    media_type = _ICON_MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return _file_response(path, media_type)


@app.get("/api/config-status")
def get_config_status() -> dict[str, Any]:
    """Return masked configuration readiness, active sticky default model, and full failover chain."""
    settings = load_settings()
    missing = settings.validate_credentials()
    model_ring = settings.build_text_model_ring()
    active_default = model_ring[0] if model_ring else settings.gemini_text_model
    return {
        "app_name": APP_NAME,
        "ready": len(missing) == 0,
        "missing_keys": missing,
        "default_topic": DEFAULT_TOPIC,
        "text_model": active_default,
        "verified_text_models": list(VERIFIED_TEXT_MODELS),
        "text_failover_chain": model_ring,
        "fallback_count": len(model_ring),
        "image_model": settings.gemini_image_model,
        "unsplash_configured": bool(settings.unsplash_access_key),
        "unsplash_quota": unsplash_quota_snapshot(),
        "notion_version": settings.notion_version,
        "has_hero_image": (OUTPUT_DIR / "대표이미지.png").exists(),
    }


@app.get("/api/publishers/status")
def get_publishers_status() -> dict[str, Any]:
    """Return masked credential status for Instagram, Google Blogger, Telegra.ph, and Image Host."""
    manager = PublishManager(load_settings())
    payload = manager.get_status_summary()
    payload["blogger_write_health"] = public_blogger_write_health()
    payload["blogger_insert_guard"] = insert_guard_snapshot()
    return payload


@app.get("/api/blogger/write-health")
def get_blogger_write_health() -> dict[str, Any]:
    """Return Blogger API write-health status, running a due check when needed."""
    return tick_blogger_write_health()


@app.get("/api/blogger/write-health/tick")
def tick_blogger_write_health_cron() -> dict[str, Any]:
    """Cron-friendly alias that advances the Blogger write-health schedule."""
    return tick_blogger_write_health()


@app.post("/api/blogger/write-health/dismiss")
def dismiss_blogger_write_health_balloon() -> dict[str, Any]:
    """Hide the 72-hour Blogger write alert and start a fresh hourly retry cycle."""
    return dismiss_blogger_write_balloon()


@app.get("/api/blogger/oauth/start")
def start_blogger_oauth() -> RedirectResponse:
    """Redirect browser to Google OAuth 2.0 consent page to obtain a permanent Blogger refresh_token."""
    settings = load_settings()
    if not settings.blogger_client_id or not settings.blogger_client_secret:
        raise HTTPException(
            status_code=400,
            detail="먼저 .env에 BLOGGER_CLIENT_ID와 BLOGGER_CLIENT_SECRET을 입력해 주세요.",
        )
    auth_url = build_blogger_oauth_authorize_url(settings.blogger_client_id)
    return RedirectResponse(url=auth_url)


@app.get("/api/blogger/oauth/callback", response_class=HTMLResponse)
def handle_blogger_oauth_callback(
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> HTMLResponse:
    """Receive Google OAuth code, persist BLOGGER_REFRESH_TOKEN & BLOGGER_BLOG_ID to .env, and show confirmation."""
    if error:
        safe_err = html.escape(error)
        return HTMLResponse(
            status_code=400,
            content=f"<h2>Google Blogger 승인 취소/오류: {safe_err}</h2><p><a href='/'>OmniPost로 돌아가기</a></p>",
        )
    if not code:
        raise HTTPException(status_code=400, detail="Missing OAuth authorization code")

    settings = load_settings()
    try:
        info = exchange_blogger_auth_code(
            client_id=settings.blogger_client_id,
            client_secret=settings.blogger_client_secret,
            code=code,
        )
        blog_name = html.escape(info.get("blog_name") or "(블로그 미개설 — blogger.com에서 생성 시 자동 인식)")
        blog_url = html.escape(info.get("blog_url") or "https://www.blogger.com")
        return HTMLResponse(
            content=f"""<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><title>OmniPost — Google Blogger 연결 완료</title></head>
            <body style="background:#0f172a;color:#f8fafc;font-family:sans-serif;padding:48px;text-align:center;">
              <div style="max-width:540px;margin:0 auto;background:#1e293b;padding:32px;border-radius:16px;border:1px solid #10b981;">
                <h2 style="color:#34d399;margin-top:0;">✅ Google Blogger 영구 연동 완료!</h2>
                <p>연결된 블로그: <strong>{blog_name}</strong><br><a href="{blog_url}" target="_blank" style="color:#38bdf8;">{blog_url}</a></p>
                <p style="color:#94a3b8;font-size:0.9rem;">.env에 <code>BLOGGER_REFRESH_TOKEN</code>과 <code>BLOGGER_BLOG_ID</code>가 자동 저장되었습니다.</p>
                <a href="/" style="display:inline-block;margin-top:16px;padding:12px 24px;background:#6366f1;color:#fff;text-decoration:none;border-radius:10px;font-weight:700;">🚀 OmniPost 스튜디오로 돌아가기</a>
              </div>
            </body></html>"""
        )
    except Exception as exc:  # noqa: BLE001
        safe_exc = html.escape(str(exc))
        return HTMLResponse(
            status_code=500,
            content=f"<h2>Google Blogger 토큰 교환 실패</h2><pre>{safe_exc}</pre><p><a href='/'>OmniPost로 돌아가기</a></p>",
        )


@app.get("/api/latest-outputs")
def get_latest_outputs() -> dict[str, Any]:
    """Load pre-existing generated deliverables from 결과물/*.md so publishing UI works immediately on load."""
    ig_file = OUTPUT_DIR / "인스타그램.md"
    blog_file = OUTPUT_DIR / "블로그.md"
    tg_file = OUTPUT_DIR / "텔레그래프.md"
    hero_file = OUTPUT_DIR / "대표이미지.png"

    if not (ig_file.exists() and blog_file.exists()):
        return {"available": False}

    ig_raw = ig_file.read_text(encoding="utf-8")
    ig_caption = ""
    ig_tags = ""
    if "## 캡션 본문" in ig_raw:
        after_cap = ig_raw.split("## 캡션 본문", 1)[1]
        parts = re.split(r"## 추천 해시태그.*", after_cap)
        ig_caption = parts[0].strip()
        if len(parts) > 1:
            ig_tags = parts[1].strip()
    ig_full = f"{ig_caption}\n\n{ig_tags}".strip() if ig_caption else ig_raw.strip()

    blog_raw = blog_file.read_text(encoding="utf-8")
    blog_lines = blog_raw.splitlines()
    blog_title = blog_lines[0].lstrip("#").strip() if blog_lines else ""
    blog_body = blog_raw.split("---", 1)[1].strip() if "---" in blog_raw else "\n".join(blog_lines[1:]).strip()

    tg_title = f"{blog_title[:42]}" if blog_title else DEFAULT_TOPIC
    tg_text = ""
    if tg_file.exists():
        tg_raw = tg_file.read_text(encoding="utf-8")
        tg_lines = tg_raw.splitlines()
        if tg_lines:
            tg_title = tg_lines[0].lstrip("#").strip() or tg_title
        if "## 브리핑 원문" in tg_raw:
            tg_text = tg_raw.split("## 브리핑 원문", 1)[1].strip()
        else:
            tg_text = tg_raw.strip()
    else:
        tg_text = (
            "2026년 직장인의 하루는 출근길 메일 정리를 시작으로 완전히 달라집니다. "
            "AI 에이전트가 반복 업무를 5분 만에 끝내고 기획의 질을 극대화하는 시대! #AI에이전트 #업무자동화 #미래업무"
        )

    notion_row_ids: dict[str, str] = {}
    if NOTION_STATE_PATH.exists():
        try:
            st = json.loads(NOTION_STATE_PATH.read_text(encoding="utf-8"))
            notion_row_ids = st.get("default_row_ids") or {}
        except Exception:  # noqa: BLE001
            notion_row_ids = {}

    return {
        "available": True,
        "has_hero_image": hero_file.exists(),
        "image_path": "결과물/대표이미지.png",
        "notion_row_ids": notion_row_ids,
        "contents": {
            "instagram": ig_full,
            "blog": {"title": blog_title, "body": blog_body},
            "telegraph": {"title": tg_title, "text": tg_text},
        },
    }


@app.post("/api/publish")
async def publish_selected_platforms(payload: MultiPlatformPublishRequest) -> dict[str, Any]:
    """Execute parallel Dry-Run or Live publishing across Instagram, Google Blogger, and Telegra.ph."""
    allowed = {"instagram", "blog", "telegraph"}
    selected: list[str] = []
    for item in payload.platforms:
        key = item.strip().lower()
        if key not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported platform '{item}'. Allowed: instagram, blog, telegraph",
            )
        if key not in selected:
            selected.append(key)

    tg_content = payload.contents.telegraph
    if isinstance(tg_content, str):
        tg_title = payload.contents.blog.title or DEFAULT_TOPIC
        tg_text = tg_content
    else:
        tg_title = tg_content.title or payload.contents.blog.title or DEFAULT_TOPIC
        tg_text = tg_content.text

    manager = PublishManager(load_settings())
    requests_list: list[PublishRequest] = []
    for platform in selected:
        if platform == "instagram":
            requests_list.append(
                PublishRequest(
                    platform="instagram",
                    text=payload.contents.instagram,
                    image_path=payload.image_path,
                    dry_run=payload.dry_run,
                    attach_image=True,
                    notion_row_id=payload.notion_row_ids.get("instagram"),
                )
            )
        elif platform == "blog":
            requests_list.append(
                PublishRequest(
                    platform="blog",
                    title=payload.contents.blog.title,
                    body=payload.contents.blog.body,
                    image_path=payload.image_path,
                    dry_run=payload.dry_run,
                    blog_status=payload.blog_status,
                    attach_image=payload.attach_image,
                    notion_row_id=payload.notion_row_ids.get("blog"),
                )
            )
        elif platform == "telegraph":
            requests_list.append(
                PublishRequest(
                    platform="telegraph",
                    title=tg_title,
                    text=tg_text,
                    image_path=payload.image_path,
                    dry_run=payload.dry_run,
                    attach_image=payload.attach_image,
                    notion_row_id=payload.notion_row_ids.get("telegraph"),
                )
            )

    results = await manager.publish_platforms(requests_list)
    all_ok = all(r.success for r in results)
    return {
        "overall_success": all_ok,
        "dry_run": payload.dry_run,
        "results": [r.to_dict() for r in results],
    }


@app.post("/api/run")
def trigger_pipeline(request: PipelineRunRequest) -> dict[str, Any]:
    """Start the automation pipeline asynchronously and return job_id for live progress tracking."""
    settings = load_settings()
    missing = settings.validate_credentials()
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"필수 환경변수(.env)가 설정되지 않았습니다: {', '.join(missing)}",
        )

    job_id = uuid.uuid4().hex[:12]
    now_label = datetime.now(KST).strftime("%H:%M:%S")
    total_steps = 4 + (1 if request.enable_ab_test else 0) + (1 if request.auto_publish else 0)
    job_state: dict[str, Any] = {
        "job_id": job_id,
        "status": "running",
        "topic": request.topic.strip(),
        "enable_ab_test": request.enable_ab_test,
        "auto_publish": request.auto_publish,
        "current_step": 0,
        "total_steps": total_steps,
        "progress_percent": 5,
        "logs": [f"[{now_label}] [{APP_NAME}] 파이프라인 트리거 수신 완료 (주제: {request.topic.strip()})"],
        "result": None,
        "error": None,
        "started_ts": time.time(),
    }
    with _JOBS_LOCK:
        _JOBS[job_id] = job_state

    if IS_VERCEL:
        # Serverless hosts freeze background threads after the response is sent.
        _execute_pipeline_job(job_id, request.topic.strip(), request.enable_ab_test, request.auto_publish)
        with _JOBS_LOCK:
            finished = dict(_JOBS[job_id])
        return {
            "job_id": job_id,
            "status": finished.get("status", "failed"),
            "result": finished.get("result"),
            "error": finished.get("error"),
        }

    worker = threading.Thread(
        target=_execute_pipeline_job,
        args=(job_id, request.topic.strip(), request.enable_ab_test, request.auto_publish),
        daemon=True,
    )
    worker.start()
    return {"job_id": job_id, "status": "running"}


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str) -> dict[str, Any]:
    """Poll live step progress, execution logs, and final generated content."""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return dict(job)


class NotionConsoleGenerateRequest(BaseModel):
    """Optional override payload when triggering Gemini generation for the Notion top console."""

    topic: str = ""
    user_notes: str = ""


class NotionConsolePublishRequest(BaseModel):
    """Payload for publishing edited contents from the Notion top console."""

    dry_run: bool = False


class NotionConsoleLoadDraftRequest(BaseModel):
    """Payload for restoring a saved draft back into the Notion top console."""

    draft_id: str = Field(min_length=2)


@app.get("/api/hero-image")
def serve_latest_hero_image() -> FileResponse:
    """Serve the generated hero image PNG for live preview in the web UI."""
    image_path = OUTPUT_DIR / "대표이미지.png"
    if not image_path.exists():
        raise HTTPException(status_code=404, detail="Hero image has not been generated yet")
    return FileResponse(image_path, media_type="image/png")


class WebDeskGenerateRequest(BaseModel):
    """Payload for generating 3-channel drafts + 16:9 image from the OmniPost Web Desk."""

    topic: str = Field(min_length=1, max_length=200)
    user_notes: str = ""
    sync_notion: bool = True


class WebDeskImageUploadRequest(BaseModel):
    """Base64 data URL image upload from the OmniPost Web Desk."""

    data_url: str = Field(min_length=20)
    topic: str = ""
    sync_notion: bool = True


class WebDeskDraftRequest(BaseModel):
    """Payload for saving a draft from the OmniPost Web Desk."""

    topic: str = ""
    user_notes: str = ""
    blog_title: str = ""
    blog_body: str = ""
    instagram_text: str = ""
    telegraph_title: str = ""
    telegraph_text: str = ""
    active_draft_id: str = ""
    sync_notion: bool = True


class WebDeskPublishRequest(BaseModel):
    """Payload for publishing edited contents from the OmniPost Web Desk."""

    topic: str = ""
    user_notes: str = ""
    blog_title: str = ""
    blog_body: str = ""
    instagram_text: str = ""
    telegraph_title: str = ""
    telegraph_text: str = ""
    platforms: list[str] = Field(default_factory=lambda: ["blog", "instagram", "telegraph"])
    dry_run: bool = False
    blog_status: str = "publish"
    attach_image: bool = True
    active_draft_id: str = ""
    sync_notion: bool = True


class DailyTopicPublishRequest(BaseModel):
    """One-click generate + 3-channel publish from the daily topic menu."""

    topic: str = Field(min_length=2, max_length=200)
    user_notes: str = ""
    dry_run: bool = False
    sync_notion: bool = True


@app.get("/api/desk/overview")
def get_web_desk_overview() -> dict[str, Any]:
    """Return Notion My OmniPosting page URL, saved drafts, and recent Notion archive history."""
    svc = NotionConsoleService(load_settings())
    return {
        "ok": True,
        "notion_page_url": svc.get_browser_page_url(),
        "has_hero_image": CONSOLE_HERO_PATH.exists() or (OUTPUT_DIR / "대표이미지.png").exists(),
        "drafts": svc.list_saved_drafts(),
        "history": svc.list_archive_history(limit=45),
        "published": svc.list_published_stories(limit=30),
    }


@app.get("/api/topics/daily")
def get_daily_topic_suggestions(refresh: bool = False) -> dict[str, Any]:
    """Return today's 3 AI topic suggestions for the daily topic menu."""
    payload = get_daily_ai_topics(load_settings(), force_refresh=refresh)
    return {"ok": True, **payload}


@app.get("/api/published")
def get_published_story_list() -> dict[str, Any]:
    """Return grouped live-published stories and channel URLs."""
    svc = NotionConsoleService(load_settings())
    return {
        "ok": True,
        "published": svc.list_published_stories(limit=30),
    }


@app.post("/api/desk/quick-publish")
async def quick_publish_topic(payload: DailyTopicPublishRequest) -> dict[str, Any]:
    """Generate Notion-synced drafts for a topic and publish them to all 3 public channels."""
    svc = NotionConsoleService(load_settings())
    try:
        generated = svc.generate_for_web_desk(
            topic=payload.topic,
            user_notes=payload.user_notes,
            sync_notion=payload.sync_notion,
        )
        published = await svc.publish_from_web_desk(
            generated,
            platforms=["blog", "instagram", "telegraph"],
            dry_run=payload.dry_run,
            blog_status="publish",
            attach_image=True,
            sync_notion=payload.sync_notion,
        )
        return {
            "ok": True,
            "generated": generated,
            "data": published,
            "published": svc.list_published_stories(limit=30),
            "history": svc.list_archive_history(limit=45),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/desk/hero-image")
def serve_web_desk_hero_image() -> FileResponse:
    """Serve active Web Desk hero image (.notion_console_hero.png or fallback 대표이미지.png)."""
    target = CONSOLE_HERO_PATH if CONSOLE_HERO_PATH.exists() else (OUTPUT_DIR / "대표이미지.png")
    if not target.exists():
        raise HTTPException(status_code=404, detail="No hero image available")
    return FileResponse(target, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/desk/upload-image")
def upload_web_desk_custom_image(payload: WebDeskImageUploadRequest) -> dict[str, Any]:
    """Accept a user-uploaded/dragged photo (base64 data URL), optimize to PNG, and mirror to Notion."""
    raw_str = payload.data_url.strip()
    if "," in raw_str:
        raw_str = raw_str.split(",", 1)[1]
    try:
        img_bytes = base64.b64decode(raw_str)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="유효하지 않은 이미지 데이터입니다.") from exc

    svc = NotionConsoleService(load_settings())
    info = svc.upload_custom_image_for_desk(img_bytes, topic=payload.topic, sync_notion=payload.sync_notion)
    return {"ok": True, "image": info}


@app.post("/api/desk/generate")
def generate_web_desk_contents(payload: WebDeskGenerateRequest) -> dict[str, Any]:
    """Generate 3-channel drafts + 16:9 hero image for the Web Desk and optionally mirror into Notion."""
    svc = NotionConsoleService(load_settings())
    try:
        data = svc.generate_for_web_desk(
            topic=payload.topic,
            user_notes=payload.user_notes,
            sync_notion=payload.sync_notion,
        )
        return {"ok": True, "data": data}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/desk/save-draft")
def save_web_desk_draft(payload: WebDeskDraftRequest) -> dict[str, Any]:
    """Save current Web Desk draft into Notion 'My OmniPosting' Archive DB and local draft store."""
    svc = NotionConsoleService(load_settings())
    try:
        saved = svc.save_draft_from_web_desk(
            payload.model_dump(),
            active_draft_id=payload.active_draft_id,
            sync_notion=payload.sync_notion,
        )
        return {
            "ok": True,
            "draft": saved,
            "drafts": svc.list_saved_drafts(),
            "history": svc.list_archive_history(limit=45),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/desk/load-draft")
def load_web_desk_draft(payload: NotionConsoleLoadDraftRequest, sync_notion: bool = True) -> dict[str, Any]:
    """Load a saved draft into Web Desk (and mirror into Notion 'My OmniPosting' if sync_notion=True)."""
    svc = NotionConsoleService(load_settings())
    try:
        if sync_notion:
            target = svc.load_draft_into_console(payload.draft_id)
        else:
            drafts = svc.list_saved_drafts()
            target = next((d for d in drafts if d.get("draft_id") == payload.draft_id), None)
            if not target:
                raise ValueError(f"임시저장 초안({payload.draft_id})을 찾을 수 없습니다.")
            draft_img = Path(target.get("draft_image_path") or "")
            if draft_img.exists():
                CONSOLE_HERO_PATH.write_bytes(draft_img.read_bytes())
        return {"ok": True, "draft": target}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/desk/publish")
async def publish_web_desk_contents(payload: WebDeskPublishRequest) -> dict[str, Any]:
    """Publish Web Desk edited contents to selected channels, archive to Notion DB, and return live URLs."""
    allowed = {"blog", "instagram", "telegraph"}
    selected = [p.strip().lower() for p in payload.platforms if p.strip().lower() in allowed]
    if not selected:
        raise HTTPException(status_code=400, detail="배포할 채널을 최소 1개 이상 선택해 주세요.")

    svc = NotionConsoleService(load_settings())
    try:
        res = await svc.publish_from_web_desk(
            payload.model_dump(),
            platforms=selected,
            dry_run=payload.dry_run,
            blog_status=payload.blog_status,
            attach_image=payload.attach_image,
            active_draft_id=payload.active_draft_id,
            sync_notion=payload.sync_notion,
        )
        return {
            "ok": True,
            "data": res,
            "drafts": svc.list_saved_drafts(),
            "history": svc.list_archive_history(limit=45),
            "published": svc.list_published_stories(limit=30),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/desk/history")
def get_web_desk_history() -> dict[str, Any]:
    """Return latest accumulated rows from Notion 'My OmniPosting' Archive Inline DB."""
    svc = NotionConsoleService(load_settings())
    return {
        "ok": True,
        "history": svc.list_archive_history(limit=45),
        "published": svc.list_published_stories(limit=30),
    }


@app.post("/api/notion-console/init")
def init_notion_console() -> dict[str, Any]:
    """Ensure the fixed authoring & publishing menu console is provisioned at the top of Notion."""
    svc = NotionConsoleService(load_settings())
    return {"ok": True, "console": svc.ensure_console_layout()}


@app.get("/api/notion-console/snapshot")
def get_notion_console_snapshot() -> dict[str, Any]:
    """Read current live inputs and edited texts from the Notion top fixed console."""
    svc = NotionConsoleService(load_settings())
    return {"ok": True, "snapshot": svc.read_console_snapshot()}


@app.post("/api/notion-console/generate")
def run_notion_console_generate(payload: NotionConsoleGenerateRequest | None = None) -> dict[str, Any]:
    """Read Topic & Notes from Notion top console, call Gemini text+image, and populate Notion edit boxes."""
    svc = NotionConsoleService(load_settings())
    try:
        res = svc.generate_into_console(
            override_topic=(payload.topic if payload else ""),
            override_notes=(payload.user_notes if payload else ""),
        )
        return {"ok": True, "data": res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/notion-console/save-draft")
def run_notion_console_save_draft() -> dict[str, Any]:
    """Archive current Notion console contents as a saved draft without external publishing."""
    svc = NotionConsoleService(load_settings())
    try:
        draft = svc.save_console_draft()
        return {"ok": True, "draft": draft}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/notion-console/drafts")
def list_notion_console_drafts() -> dict[str, Any]:
    """Return saved drafts available to reload into the Notion top console."""
    svc = NotionConsoleService(load_settings())
    return {"ok": True, "drafts": svc.list_saved_drafts()}


@app.post("/api/notion-console/load-draft")
def run_notion_console_load_draft(payload: NotionConsoleLoadDraftRequest) -> dict[str, Any]:
    """Load a selected draft back into the Notion top console."""
    svc = NotionConsoleService(load_settings())
    try:
        loaded = svc.load_draft_into_console(payload.draft_id)
        return {"ok": True, "draft": loaded}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/notion-console/publish")
async def run_notion_console_publish(payload: NotionConsolePublishRequest | None = None) -> dict[str, Any]:
    """Publish Notion-edited contents to Instagram, Google Blogger, and Telegra.ph, archive to DB, and reset console."""
    svc = NotionConsoleService(load_settings())
    try:
        res = await svc.publish_from_console(dry_run=(payload.dry_run if payload else False))
        return {"ok": True, "data": res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/notion-console/reset")
def run_notion_console_reset() -> dict[str, Any]:
    """Reset Notion top console boxes back to clean placeholders."""
    svc = NotionConsoleService(load_settings())
    return {"ok": True, "data": svc.reset_console_inputs()}


@app.get("/notion-console", response_class=HTMLResponse)
def serve_notion_console_bridge_ui(action: str = Query(default="generate")) -> HTMLResponse:
    """Interactive bridge popup opened when clicking pill buttons inside the Notion 'My OmniPosting' page."""
    safe_action = html.escape(action.strip().lower())
    console_url = ""
    if NOTION_STATE_PATH.exists():
        try:
            st = json.loads(NOTION_STATE_PATH.read_text(encoding="utf-8"))
            console_url = ((st.get("my_omniposting") or {}).get("console_page_url") or "").strip()
        except Exception:  # noqa: BLE001
            console_url = ""
    back_link_html = (
        f'<a class="btn btn-primary" href="{html.escape(console_url)}">🎛️ My OmniPosting 페이지 열기</a>'
        if console_url
        else ""
    )
    page_html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="theme-color" content="#0b1120">
  <link rel="manifest" href="/manifest.webmanifest">
  <link rel="icon" href="/favicon.ico" sizes="any">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <title>OmniPost — Notion 메뉴 실행 브리지</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 36px 18px; background: #0f172a; color: #f8fafc;
      font-family: 'Pretendard', -apple-system, BlinkMacSystemFont, 'Malgun Gothic', sans-serif;
    }}
    .card {{
      max-width: 680px; margin: 0 auto; background: #1e293b; border: 1px solid #334155;
      border-radius: 18px; padding: 28px; box-shadow: 0 20px 50px rgba(0,0,0,0.45);
    }}
    h1 {{ margin: 0 0 8px; font-size: 1.35rem; color: #f1f5f9; }}
    .sub {{ color: #94a3b8; font-size: 0.92rem; margin-bottom: 20px; line-height: 1.5; }}
    .box {{
      background: #0f172a; border: 1px solid #334155; border-radius: 12px;
      padding: 16px; margin-bottom: 16px; line-height: 1.6; font-size: 0.93rem;
    }}
    .btn {{
      display: inline-block; border: none; cursor: pointer; font-weight: 700;
      padding: 12px 20px; border-radius: 10px; font-size: 0.95rem; text-decoration: none;
      margin-right: 8px; margin-top: 8px; transition: opacity 0.15s;
    }}
    .btn:hover {{ opacity: 0.9; }}
    .btn-primary {{ background: #6366f1; color: #fff; }}
    .btn-green {{ background: #10b981; color: #052e16; }}
    .btn-amber {{ background: #f59e0b; color: #1e1b4b; }}
    .btn-gray {{ background: #334155; color: #e2e8f0; }}
    input, textarea {{
      width: 100%; background: #0f172a; border: 1px solid #475569; color: #f8fafc;
      border-radius: 10px; padding: 11px 13px; font-size: 0.95rem; margin-top: 6px; margin-bottom: 12px;
    }}
    .spinner {{
      display: inline-block; width: 18px; height: 18px; border: 3px solid #38bdf8;
      border-top-color: transparent; border-radius: 50%; animation: spin 0.8s linear infinite;
      vertical-align: middle; margin-right: 8px;
    }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    .draft-item {{
      display: flex; justify-content: space-between; align-items: center; gap: 12px;
      background: #0f172a; border: 1px solid #334155; border-radius: 12px; padding: 14px; margin-bottom: 10px;
    }}
    a.link {{ color: #38bdf8; font-weight: 600; text-decoration: none; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>🎛️ OmniPost × Notion 고정 메뉴 연동</h1>
    <div class="sub" id="subtitle">Notion 상단 메뉴판과 실시간 통신하고 있습니다...</div>
    <div id="content">
      <div class="box"><span class="spinner"></span> 요청을 준비하고 있습니다...</div>
    </div>
    <div style="margin-top:18px; border-top:1px solid #334155; padding-top:14px;">
      {back_link_html}
      <button class="btn btn-gray" onclick="window.close()">← Notion 화면으로 돌아가기 (탭 닫기)</button>
      <a class="btn btn-gray" href="/">OmniPost 웹 스튜디오 열기</a>
    </div>
  </div>
<script>
const ACTION = "{safe_action}";
const contentEl = document.getElementById("content");
const subEl = document.getElementById("subtitle");

function esc(s) {{
  const d = document.createElement("div");
  d.textContent = s || "";
  return d.innerHTML;
}}

async function runGenerate(overrideTopic = "", overrideNotes = "") {{
  subEl.textContent = "1단계: Notion 입력창에서 주제와 메모를 읽어 Gemini API로 글과 16:9 이미지를 생성 중입니다 (약 15~25초)...";
  contentEl.innerHTML = '<div class="box"><span class="spinner"></span> <strong>Gemini 7-모델 무중단 엔진 실행 중...</strong><br>완료되는 즉시 Notion 상단 2단계 편집창에 대표 이미지와 3채널 원고가 자동으로 채워집니다.</div>';
  const res = await fetch("/api/notion-console/generate", {{
    method: "POST",
    headers: {{"Content-Type": "application/json"}},
    body: JSON.stringify({{topic: overrideTopic, user_notes: overrideNotes}})
  }});
  const data = await res.json();
  if (!res.ok) {{
    contentEl.innerHTML = `
      <div class="box" style="border-color:#f59e0b;">
        <strong>✏️ 주제를 먼저 입력해 주세요</strong><br>${{esc(data.detail || "주제가 비어 있습니다.")}}
        <div style="margin-top:12px;">
          <label>여기서 바로 주제를 입력해 Notion 메뉴판에 채울 수도 있습니다:</label>
          <input id="quickTopic" placeholder="예: 2026년 AI 에이전트가 바꾸는 직장인의 하루" />
          <label>나의 핵심 생각 · 초안 메모 (선택):</label>
          <textarea id="quickNotes" rows="3" placeholder="선택 입력: 강조하고 싶은 내 생각이나 키워드"></textarea>
          <button class="btn btn-primary" onclick="runGenerate(document.getElementById('quickTopic').value, document.getElementById('quickNotes').value)">✨ Gemini 글·그림 생성하여 Notion에 채우기</button>
        </div>
      </div>`;
    return;
  }}
  const d = data.data;
  subEl.textContent = "✅ Notion 상단 편집창에 초안과 대표 이미지 채우기 완료!";
  contentEl.innerHTML = `
    <div class="box" style="border-color:#10b981;">
      <strong style="color:#34d399;font-size:1.05rem;">✨ Gemini 생성 & Notion 메뉴판 삽입 완료!</strong><br><br>
      • <strong>주제:</strong> ${{esc(d.topic)}}<br>
      • <strong>사용 모델:</strong> <code>${{esc(d.model_used)}}</code><br>
      • <strong>구글 블로그:</strong> ${{esc(d.blog_title)}} (공백 제외 ${{d.blog_chars}}자)<br>
      • <strong>인스타그램:</strong> ${{d.instagram_chars}}자 · <strong>Telegra.ph:</strong> ${{d.telegraph_chars}}/280자<br><br>
      👉 이제 <strong>Notion 탭으로 돌아가시면</strong> 상단 2단계 편집창에 그림과 글이 모두 채워져 있습니다. 자유롭게 수정하신 뒤 <strong>[🚀 2. 3개 블로그 실시간 배포하기]</strong>를 클릭하세요!
    </div>`;
}}

async function showPublishConfirm() {{
  subEl.textContent = "Notion 상단 편집창에 작성·수정하신 최신 원고를 검수하고 있습니다...";
  contentEl.innerHTML = '<div class="box"><span class="spinner"></span> Notion 편집창 원고 읽어오는 중...</div>';
  const res = await fetch("/api/notion-console/snapshot");
  const data = await res.json();
  const s = data.snapshot || {{}};
  if (!s.topic && !s.blog_title) {{
    contentEl.innerHTML = '<div class="box" style="border-color:#ef4444;">⚠️ Notion 편집창이 비어 있습니다. 먼저 Notion에서 주제를 입력하고 <strong>[✨ 1. Gemini 글·그림 가져오기]</strong>를 실행하거나 원고를 작성해 주세요.</div>';
    return;
  }}
  subEl.textContent = "배포 전 최종 확인 — 아래 Notion 원고를 3개 공개 블로그에 동시 발행합니다.";
  contentEl.innerHTML = `
    <div class="box">
      <strong>📌 주제:</strong> ${{esc(s.topic || s.blog_title)}}<br>
      <strong>📝 구글 블로그 제목:</strong> ${{esc(s.blog_title || s.topic)}} (본문 ${{ (s.blog_body || "").length }}자)<br>
      <strong>📸 인스타그램:</strong> ${{ (s.instagram_text || "").length }}자<br>
      <strong>⚡ Telegra.ph:</strong> ${{ (s.telegraph_text || "").length }} / 280자
    </div>
    <button class="btn btn-green" onclick="executePublish(false)">🚀 지금 3개 채널 실시간 공개 배포 실행 (LIVE)</button>
    <button class="btn btn-amber" onclick="executePublish(true)">🧪 Dry-Run (외부 게시 없이 모의 검증만)</button>
  `;
}}

async function executePublish(dryRun) {{
  subEl.textContent = dryRun ? "모의 검증(Dry-Run) 실행 중..." : "Instagram · Google Blogger · Telegra.ph 3개 채널 동시 발행 및 Notion 아카이빙 중...";
  contentEl.innerHTML = '<div class="box"><span class="spinner"></span> 3개 퍼블릭 채널에 이미지와 원고를 실시간 송출하고 있습니다 (약 10~20초)...</div>';
  const res = await fetch("/api/notion-console/publish", {{
    method: "POST",
    headers: {{"Content-Type": "application/json"}},
    body: JSON.stringify({{dry_run: dryRun}})
  }});
  const payload = await res.json();
  if (!res.ok) {{
    contentEl.innerHTML = `<div class="box" style="border-color:#ef4444;">❌ 배포 오류: ${{esc(payload.detail || "실패")}}</div>`;
    return;
  }}
  const d = payload.data;
  const rows = (d.results || []).map(r => {{
    const badge = r.success ? "✅ 성공" : "❌ 실패";
    const link = r.published_url ? ` — <a class="link" href="${{esc(r.published_url)}}" target="_blank">공개 게시물 열기 ↗</a>` : "";
    const err = r.error_message ? ` (${{esc(r.error_message)}})` : "";
    return `<div>${{badge}} <strong>${{esc(r.platform.toUpperCase())}}</strong>${{link}}${{err}}</div>`;
  }}).join("");
  subEl.textContent = d.overall_success ? "🎉 3개 채널 배포 & Notion 하단 아카이브 누적 완료!" : "⚠️ 일부 채널 발행 결과를 확인해 주세요.";
  contentEl.innerHTML = `
    <div class="box" style="border-color:${{d.overall_success ? '#10b981' : '#f59e0b'}};">
      ${{rows}}
      <br><div style="color:#94a3b8;font-size:0.88rem;">Notion 하단 아카이브 표에 새 행과 발행URL이 기록되었으며, 상단 입력창은 다음 글 작성을 위해 깨끗하게 초기화되었습니다.</div>
    </div>`;
}}

async function runSaveDraft() {{
  subEl.textContent = "Notion 상단 편집창 내용을 하단 아카이브 표에 [임시저장]하고 있습니다...";
  const res = await fetch("/api/notion-console/save-draft", {{method: "POST"}});
  const data = await res.json();
  if (!res.ok) {{
    contentEl.innerHTML = `<div class="box" style="border-color:#ef4444;">⚠️ ${{esc(data.detail || "임시저장 실패")}}</div>`;
    return;
  }}
  subEl.textContent = "💾 임시저장 완료!";
  contentEl.innerHTML = `<div class="box" style="border-color:#10b981;">💾 <strong>'${{esc(data.draft.topic)}}'</strong> 초안이 Notion 하단 표에 임시저장되었고 상단 입력창이 초기화되었습니다.<br>언제든 <strong>[📂 임시저장 글 불러오기]</strong> 버튼으로 다시 불러와 이어서 편집·배포할 수 있습니다.</div>`;
}}

async function showDraftsList() {{
  subEl.textContent = "보관 중인 임시저장 초안 목록입니다. 클릭하면 Notion 상단 편집창으로 즉시 복원됩니다.";
  const res = await fetch("/api/notion-console/drafts");
  const data = await res.json();
  const list = data.drafts || [];
  if (!list.length) {{
    contentEl.innerHTML = '<div class="box">현재 보관 중인 임시저장 초안이 없습니다.</div>';
    return;
  }}
  contentEl.innerHTML = list.map(d => `
    <div class="draft-item">
      <div>
        <strong>${{esc(d.topic)}}</strong><br>
        <span style="color:#94a3b8;font-size:0.85rem;">저장일시: ${{esc(d.saved_at)}} · 블로그 제목: ${{esc(d.blog_title || "-")}}</span>
      </div>
      <button class="btn btn-primary" onclick="loadDraft('${{esc(d.draft_id)}}')">📥 상단 메뉴판으로 불러오기</button>
    </div>
  `).join("");
}}

async function loadDraft(draftId) {{
  contentEl.innerHTML = '<div class="box"><span class="spinner"></span> 선택한 초안과 대표 이미지를 Notion 상단 메뉴판으로 복원 중...</div>';
  const res = await fetch("/api/notion-console/load-draft", {{
    method: "POST",
    headers: {{"Content-Type": "application/json"}},
    body: JSON.stringify({{draft_id: draftId}})
  }});
  const data = await res.json();
  if (!res.ok) {{
    contentEl.innerHTML = `<div class="box" style="border-color:#ef4444;">❌ ${{esc(data.detail || "불러오기 실패")}}</div>`;
    return;
  }}
  subEl.textContent = "📂 Notion 상단 메뉴판 복원 완료!";
  contentEl.innerHTML = `<div class="box" style="border-color:#10b981;">✅ <strong>'${{esc(data.draft.topic)}}'</strong> 초안을 Notion 상단 편집창에 불러왔습니다! Notion 화면으로 돌아가 확인해 주세요.</div>`;
}}

function showResetConfirm() {{
  subEl.textContent = "상단 고정 입력창 초기화 확인";
  contentEl.innerHTML = `
    <div class="box">현재 Notion 상단 입력창과 미리보기 칸에 적힌 내용을 모두 비우고 초기 안내 상태로 되돌리시겠습니까?</div>
    <button class="btn btn-amber" onclick="executeReset()">🧹 네, 입력창 전체 비우기</button>
  `;
}}

async function executeReset() {{
  contentEl.innerHTML = '<div class="box"><span class="spinner"></span> Notion 상단 입력창을 깨끗하게 비우는 중...</div>';
  await fetch("/api/notion-console/reset", {{method: "POST"}});
  subEl.textContent = "🟢 초기화 완료!";
  contentEl.innerHTML = '<div class="box" style="border-color:#10b981;">✅ Notion 상단 입력창이 모두 깨끗하게 초기화되었습니다.</div>';
}}

if (ACTION === "generate") runGenerate();
else if (ACTION === "publish") showPublishConfirm();
else if (ACTION === "save_draft") runSaveDraft();
else if (ACTION === "drafts") showDraftsList();
else if (ACTION === "reset") showResetConfirm();
else runGenerate();
</script>
</body>
</html>"""
    return HTMLResponse(content=page_html)


def _execute_pipeline_job(job_id: str, topic: str, enable_ab_test: bool, auto_publish: bool) -> None:
    def on_progress(step: int, total: int, message: str) -> None:
        stamp = datetime.now(KST).strftime("%H:%M:%S")
        pct = min(98, int((step / max(1, total)) * 90) + 5)
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["current_step"] = step
                job["total_steps"] = total
                job["progress_percent"] = pct
                job["logs"].append(f"[{stamp}] ({step}/{total}) {message}")

    try:
        pipeline = ContentAutomationPipeline(load_settings())
        exec_result = pipeline.run(
            topic=topic,
            enable_ab_test=enable_ab_test,
            auto_publish=auto_publish,
            on_progress=on_progress,
        )
        with _JOBS_LOCK:
            job = _JOBS[job_id]
            job["status"] = "completed"
            job["progress_percent"] = 100
            job["result"] = exec_result.to_api_dict()
    except Exception as exc:  # noqa: BLE001
        stamp = datetime.now(KST).strftime("%H:%M:%S")
        with _JOBS_LOCK:
            job = _JOBS[job_id]
            job["status"] = "failed"
            job["error"] = str(exc)
            job["logs"].append(f"[{stamp}] ❌ 오류 발생: {exc}")
