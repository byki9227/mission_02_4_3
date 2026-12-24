"""Notion REST API service supporting 2026-12-01 Direct File Upload, page layout initialization, and inline DB rows."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import requests

from src.config import NOTION_STATE_PATH, Settings
from src.gemini_service import PlatformBundle

logger = logging.getLogger(__name__)

NOTION_API_BASE = "https://api.notion.com/v1"
KST = timezone(timedelta(hours=9))


def _rich_text(content: str, bold: bool = False, code: bool = False) -> list[dict[str, Any]]:
    """Build Notion rich_text array safely chunked within Notion's 2000-character limit per item."""
    if not content:
        return []
    chunks = [content[i : i + 1900] for i in range(0, len(content), 1900)]
    items: list[dict[str, Any]] = []
    for chunk in chunks:
        items.append(
            {
                "type": "text",
                "text": {"content": chunk},
                "annotations": {
                    "bold": bold,
                    "italic": False,
                    "strikethrough": False,
                    "underline": False,
                    "code": code,
                    "color": "default",
                },
            }
        )
    return items


def _heading_2(text: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "heading_2",
        "heading_2": {"rich_text": _rich_text(text)},
    }


def _heading_3(text: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "heading_3",
        "heading_3": {"rich_text": _rich_text(text)},
    }


def _paragraph(text: str, bold: bool = False) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {"rich_text": _rich_text(text, bold=bold)},
    }


def _callout(text: str, emoji: str = "📌", color: str = "blue_background") -> dict[str, Any]:
    return {
        "object": "block",
        "type": "callout",
        "callout": {
            "rich_text": _rich_text(text),
            "icon": {"type": "emoji", "emoji": emoji},
            "color": color,
        },
    }


def _numbered_item(text: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "numbered_list_item",
        "numbered_list_item": {"rich_text": _rich_text(text)},
    }


def _bulleted_item(text: str) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": _rich_text(text)},
    }


def _divider() -> dict[str, Any]:
    return {"object": "block", "type": "divider", "divider": {}}


def _image_upload_block(file_upload_id: str, caption: str = "") -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "image",
        "image": {
            "type": "file_upload",
            "file_upload": {"id": file_upload_id},
        },
    }
    if caption:
        block["image"]["caption"] = _rich_text(caption)
    return block


def markdown_to_notion_blocks(markdown_text: str) -> list[dict[str, Any]]:
    """Convert platform markdown text into clean Notion blocks (headings, bullets, paragraphs)."""
    blocks: list[dict[str, Any]] = []
    paragraph_buffer: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_buffer:
            joined = "\n".join(paragraph_buffer).strip()
            if joined:
                for i in range(0, len(joined), 1850):
                    blocks.append(_paragraph(joined[i : i + 1850]))
            paragraph_buffer.clear()

    for raw_line in markdown_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            flush_paragraph()
            continue
        if stripped.startswith("# "):
            flush_paragraph()
            blocks.append(_heading_2(stripped[2:].strip()))
        elif stripped.startswith("## "):
            flush_paragraph()
            blocks.append(_heading_3(stripped[3:].strip()))
        elif stripped.startswith("### "):
            flush_paragraph()
            blocks.append(_paragraph(stripped[4:].strip(), bold=True))
        elif stripped.startswith("- ") or stripped.startswith("* "):
            flush_paragraph()
            blocks.append(_bulleted_item(stripped[2:].strip()))
        else:
            paragraph_buffer.append(raw_line)

    flush_paragraph()
    return blocks[:90]


class NotionService:
    """Direct REST client for Notion API (Notion-Version: 2026-12-01 with version/schema resilience)."""

    def __init__(self, settings: Settings, state_path: Path = NOTION_STATE_PATH) -> None:
        self.settings = settings
        self.state_path = state_path
        self.active_version = settings.notion_version
        self.session = requests.Session()
        self._last_png_bytes: bytes | None = None

    def _headers(self, json_content: bool = True, version_override: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.settings.notion_api_key}",
            "Notion-Version": version_override or self.active_version,
        }
        if json_content:
            headers["Content-Type"] = "application/json"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        allow_version_fallback: bool = True,
    ) -> dict[str, Any]:
        url = f"{NOTION_API_BASE}{path}"
        is_json = files is None

        def _send() -> requests.Response:
            return self.session.request(
                method=method,
                url=url,
                headers=self._headers(json_content=is_json),
                json=json_body if is_json else None,
                files=files,
                data=data,
                timeout=45,
            )

        resp = _send()
        for attempt in range(2):
            if resp.status_code != 429:
                break
            retry_after = resp.headers.get("Retry-After") or resp.headers.get("retry-after") or "2"
            try:
                wait_s = min(max(int(float(retry_after)), 1), 5)
            except ValueError:
                wait_s = 2
            logger.warning("Notion rate limited %s %s; retrying in %ss (attempt %s)", method, path, wait_s, attempt + 1)
            time.sleep(wait_s)
            resp = _send()

        # If a workspace has not enabled 2026-12-01 yet and returns invalid_version, fall back to 2025-09-03
        if resp.status_code == 400 and allow_version_fallback:
            try:
                err_payload = resp.json()
            except Exception:  # noqa: BLE001
                err_payload = {}
            if err_payload.get("code") == "invalid_version" and self.active_version != "2025-09-03":
                logger.warning(
                    "Notion rejected version %s (%s); retrying with 2025-09-03",
                    self.active_version,
                    err_payload.get("message"),
                )
                self.active_version = "2025-09-03"
                resp = _send()

        if resp.status_code >= 400:
            raise RuntimeError(f"Notion API {method} {path} failed ({resp.status_code}): {resp.text}")
        return resp.json()

    def upload_image_direct(self, png_bytes: bytes, filename: str = "hero_image.png") -> str:
        """Execute 3-step Notion Direct File Upload workflow (steps 1 & 2) and return file_upload_id."""
        self._last_png_bytes = png_bytes
        # Step 1: Create file upload object
        created = self._request(
            "POST",
            "/file_uploads",
            json_body={
                "mode": "single_part",
                "filename": filename,
                "content_type": "image/png",
            },
        )
        file_upload_id = created["id"]

        # Step 2: Send binary PNG payload (multipart/form-data)
        sent = self._request(
            "POST",
            f"/file_uploads/{file_upload_id}/send",
            files={"file": (filename, png_bytes, "image/png")},
        )
        logger.info("Notion direct file upload succeeded: id=%s status=%s", file_upload_id, sent.get("status"))
        return file_upload_id

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def _save_state(self, state: dict[str, Any]) -> None:
        self.state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    def _list_block_children(self, block_id: str) -> list[dict[str, Any]]:
        children: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            path = f"/blocks/{block_id}/children?page_size=100"
            if cursor:
                path += f"&start_cursor={cursor}"
            resp = self._request("GET", path)
            children.extend(resp.get("results") or [])
            if not resp.get("has_more"):
                break
            cursor = resp.get("next_cursor")
            if not cursor:
                break
        return children

    def recover_existing_archive_state(self) -> dict[str, Any]:
        """Rediscover the existing OmniPost page archive DB when local runtime state is missing."""
        state = self._load_state()
        page_id = self.settings.notion_page_id
        if state.get("page_id") == page_id and state.get("database_id"):
            db_valid, refreshed_ds_id = self._verify_existing_database(state["database_id"])
            if db_valid:
                if refreshed_ds_id:
                    state["data_source_id"] = refreshed_ds_id
                return state

        try:
            children = self._list_block_children(page_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not inspect Notion page %s for archive recovery: %s", page_id, exc)
            return state

        database_id = ""
        data_source_id: str | None = None
        hero_heading_id = str(state.get("hero_heading_id") or "")
        hero_image_block_id = str(state.get("hero_image_block_id") or "")
        ab_callout_id = str(state.get("ab_callout_id") or "")
        for idx, child in enumerate(children):
            btype = child.get("type")
            payload = child.get(btype) or {}
            rich = payload.get("rich_text") or []
            text = "".join(item.get("plain_text", "") for item in rich) if isinstance(rich, list) else ""
            if btype == "heading_2" and "최신 생성 대표 이미지" in text:
                hero_heading_id = child["id"]
                if idx + 1 < len(children) and children[idx + 1].get("type") == "image":
                    hero_image_block_id = children[idx + 1]["id"]
            if btype == "child_database" and not database_id:
                database_id = child["id"]
            if btype == "callout" and ("A/B" in text or "친근" in text or "전문" in text):
                ab_callout_id = child["id"]

        if database_id:
            db_valid, data_source_id = self._verify_existing_database(database_id)
            if db_valid:
                state.update(
                    {
                        "page_id": page_id,
                        "database_id": database_id,
                        "data_source_id": data_source_id or state.get("data_source_id"),
                        "hero_heading_id": hero_heading_id,
                        "hero_image_block_id": hero_image_block_id,
                        "ab_callout_id": ab_callout_id,
                    }
                )
                self._save_state(state)
                logger.info("Recovered Notion archive state from existing page %s", page_id)
        return state

    def _verify_existing_database(self, database_id: str) -> tuple[bool, str | None]:
        """Check whether stored inline database still exists and is not archived/trashed."""
        if not database_id:
            return False, None
        try:
            db_obj = self._request("GET", f"/databases/{database_id}")
            if db_obj.get("archived") or db_obj.get("in_trash"):
                return False, None
            data_sources = db_obj.get("data_sources") or []
            ds_id = data_sources[0]["id"] if data_sources else None
            return True, ds_id
        except Exception as exc:  # noqa: BLE001
            if "429" in str(exc) or "rate_limited" in str(exc):
                logger.warning("Notion rate limited while verifying database %s; keeping stored id", database_id)
                return True, None
            logger.warning("Stored Notion database %s is no longer valid: %s", database_id, exc)
            return False, None

    @staticmethod
    def _database_properties_schema() -> dict[str, Any]:
        return {
            "제목": {"title": {}},
            "플랫폼": {
                "select": {
                    "options": [
                        {"name": "인스타그램", "color": "pink"},
                        {"name": "구글 블로그", "color": "green"},
                        {"name": "Telegra.ph", "color": "blue"},
                    ]
                }
            },
            "톤버전": {
                "select": {
                    "options": [
                        {"name": "기본(v3)", "color": "purple"},
                        {"name": "A_친근함", "color": "yellow"},
                        {"name": "B_전문적", "color": "gray"},
                    ]
                }
            },
            "주제": {"rich_text": {}},
            "대표이미지": {"files": {}},
            "글자수": {"number": {"format": "number"}},
            "생성일시": {"date": {}},
            "발행상태": {
                "select": {
                    "options": [
                        {"name": "미발행", "color": "default"},
                        {"name": "발행완료", "color": "green"},
                        {"name": "실패", "color": "red"},
                    ]
                }
            },
            "발행URL": {"url": {}},
        }

    def _create_inline_database(self, parent_page_id: str) -> tuple[str, str | None]:
        """Create an inline database under parent_page_id compatible with 2026-12-01 (initial_data_source) and legacy."""
        props = self._database_properties_schema()
        title_rt = _rich_text("OmniPost — 소셜 미디어 콘텐츠 자동 생성 아카이브")

        # Try 2025-09-03 / 2026-12-01 initial_data_source payload first
        modern_body = {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "title": title_rt,
            "is_inline": True,
            "initial_data_source": {"properties": props},
        }
        try:
            db_resp = self._request("POST", "/databases", json_body=modern_body)
        except RuntimeError as exc:
            logger.info("Retrying inline DB creation with top-level properties schema: %s", exc)
            legacy_body = {
                "parent": {"type": "page_id", "page_id": parent_page_id},
                "title": title_rt,
                "is_inline": True,
                "properties": props,
            }
            db_resp = self._request("POST", "/databases", json_body=legacy_body)

        database_id = db_resp["id"]
        data_sources = db_resp.get("data_sources") or []
        data_source_id = data_sources[0]["id"] if data_sources else None

        if not data_source_id:
            try:
                refreshed = self._request("GET", f"/databases/{database_id}")
                ds_list = refreshed.get("data_sources") or []
                if ds_list:
                    data_source_id = ds_list[0]["id"]
            except Exception:  # noqa: BLE001
                pass

        # Ensure properties exist on the data source in case initial_data_source omitted any custom columns
        if data_source_id:
            try:
                ds_obj = self._request("GET", f"/data_sources/{data_source_id}")
                existing_props = ds_obj.get("properties") or {}
                if "플랫폼" not in existing_props:
                    self._request("PATCH", f"/data_sources/{data_source_id}", json_body={"properties": props})
            except Exception as exc:  # noqa: BLE001
                logger.debug("Data source property check skipped/completed: %s", exc)

        return database_id, data_source_id

    def sync_pipeline_results(
        self,
        *,
        topic: str,
        bundles: list[PlatformBundle],
        hero_png_bytes: bytes,
        visual_prompt: str,
        ab_summary_lines: list[str],
    ) -> dict[str, Any]:
        """Upload hero image directly, initialize Notion page structure if needed, and insert all platform rows."""
        page_id = self.settings.notion_page_id
        page_meta = self._request("GET", f"/pages/{page_id}")
        page_url = page_meta.get("url", "")

        file_upload_id = self.upload_image_direct(hero_png_bytes, filename="hero_image.png")

        state = self.recover_existing_archive_state()
        db_valid = False
        database_id = ""
        data_source_id: str | None = None
        if state.get("page_id") == page_id and state.get("database_id"):
            db_valid, refreshed_ds_id = self._verify_existing_database(state["database_id"])
            if db_valid:
                database_id = state["database_id"]
                data_source_id = refreshed_ds_id or state.get("data_source_id")

        now_kst = datetime.now(KST)
        iso_timestamp = now_kst.isoformat(timespec="seconds")

        if not db_valid:
            # First-time initialization: build Sections 1, 2, 3, Heading 4 -> Inline DB -> Section 5 in exact order
            intro_blocks: list[dict[str, Any]] = [
                _callout(
                    "📌 1. 프로젝트 개요 (OmniPost)\n"
                    "• 프로젝트명: OmniPost — AI 기반 멀티채널 콘텐츠 자동 생성 · 3대 퍼블릭 채널 실시간 발행 허브\n"
                    "• 미션 목적: 단일 주제 입력만으로 인스타그램·구글 블로그(Google Blogger)·Telegra.ph 맞춤형 텍스트와 대표 이미지를 동시 생성·검증·아카이빙 및 실시간 공개 발행하는 End-to-End 자동화 시스템\n"
                    "• 사용 도구: Antigravity, Google Gemini API (7-Model Sticky Failover), FastAPI, Notion REST API, Meta Graph API, Google Blogger API v3, Telegra.ph API\n"
                    "• 핵심 특징: 코드 레벨 글자 수·해시태그·소제목 자동 검증 및 보정, Notion 대표 이미지 직접 업로드, 친근한 톤(A) vs 전문적인 톤(B) 병렬 A/B 테스트, 3대 채널 무과금 영구 공개 발행 및 발행URL 자동 기록",
                    emoji="🚀",
                    color="blue_background",
                ),
                _heading_2("⚙️ 2. 작업 과정 요약"),
                _numbered_item("웹 폼 주제 입력 및 트리거: FastAPI 웹 UI(127.0.0.1:8000)에서 주제와 A/B 테스트·자동 공개 발행 옵션을 입력받아 파이프라인 즉시 실행"),
                _numbered_item("Gemini 3종 텍스트·A/B 병렬 생성 및 제약 검증: v3 JSON 프롬프트로 원고 생성 후 Telegra.ph 280자·구글 블로그 500자+·인스타 해시태그 조건 코드 검증 및 자동 보정"),
                _numbered_item("주제 맞춤형 16:9 대표 이미지 생성: 텍스트 모델이 영문 에디토리얼 비주얼 프롬프트를 설계하고 Gemini 이미지 모델이 고해상도 PNG 렌더링 및 4MB 이하 자동 최적화"),
                _numbered_item("Notion Direct Upload 및 인라인 DB 자동 적재: 3단계 File Upload API로 대표 이미지를 직접 업로드하고 플랫폼·톤버전별 행과 상세 본문 자동 기록"),
                _divider(),
                _heading_2("🖼️ 3. 최신 생성 대표 이미지"),
                _image_upload_block(
                    file_upload_id,
                    caption=f"[{now_kst.strftime('%Y-%m-%d %H:%M')}] 주제: {topic}",
                ),
                _heading_2("📊 4. 플랫폼별 자동 생성 결과물"),
            ]
            appended_intro = self._request(
                "PATCH",
                f"/blocks/{page_id}/children",
                json_body={"children": intro_blocks},
            )
            results_list = appended_intro.get("results") or []
            hero_heading_id = results_list[7]["id"] if len(results_list) > 7 else ""
            hero_image_block_id = results_list[8]["id"] if len(results_list) > 8 else ""

            database_id, data_source_id = self._create_inline_database(page_id)

            ab_blocks = self._build_ab_section_blocks(topic=topic, ab_summary_lines=ab_summary_lines)
            appended_outro = self._request(
                "PATCH",
                f"/blocks/{page_id}/children",
                json_body={"children": ab_blocks},
            )
            outro_results = appended_outro.get("results") or []
            ab_callout_id = outro_results[-1]["id"] if outro_results else ""

            previous_console = (self._load_state() or {}).get("my_omniposting")
            state = {
                "page_id": page_id,
                "database_id": database_id,
                "data_source_id": data_source_id,
                "hero_heading_id": hero_heading_id,
                "hero_image_block_id": hero_image_block_id,
                "ab_callout_id": ab_callout_id,
                "initialized_at": iso_timestamp,
            }
            if previous_console:
                state["my_omniposting"] = previous_console
            self._save_state(state)
        else:
            # Re-run: refresh latest hero image block right under Section 3 heading without duplicating DB or headers
            self._refresh_hero_image_and_ab_summary(
                page_id=page_id,
                state=state,
                file_upload_id=file_upload_id,
                topic=topic,
                timestamp_label=now_kst.strftime("%Y-%m-%d %H:%M"),
                ab_summary_lines=ab_summary_lines,
            )

        created_rows: list[dict[str, str]] = []
        default_row_ids: dict[str, str] = {}
        platform_key_map = {"인스타그램": "instagram", "구글 블로그": "blog", "Telegra.ph": "telegraph"}
        self._ensure_publish_properties(database_id=database_id, data_source_id=data_source_id)

        for bundle in bundles:
            platform_specs = [
                (
                    "인스타그램",
                    f"[인스타그램 | {bundle.tone_code}] {topic}",
                    bundle.instagram.full_text,
                    bundle.instagram.metrics.char_count_with_spaces,
                    f"캡션 공백포함 {bundle.instagram.metrics.char_count_with_spaces}자 | 해시태그 {bundle.instagram.metrics.hashtag_count}개 | 보정 {bundle.instagram.metrics.repair_attempts}회",
                ),
                (
                    "구글 블로그",
                    f"[구글 블로그 | {bundle.tone_code}] {bundle.blog.title}",
                    bundle.blog.full_text,
                    bundle.blog.metrics.char_count_without_spaces,
                    f"본문 공백제외 {bundle.blog.metrics.char_count_without_spaces}자 (공백포함 {bundle.blog.metrics.char_count_with_spaces}자) | 소제목(##) {bundle.blog.metrics.subheading_count}개 | 보정 {bundle.blog.metrics.repair_attempts}회",
                ),
                (
                    "Telegra.ph",
                    f"[Telegra.ph | {bundle.tone_code}] {bundle.telegraph.title}",
                    f"# {bundle.telegraph.title}\n\n{bundle.telegraph.full_text}",
                    bundle.telegraph.metrics.char_count_with_spaces,
                    f"핵심 브리핑 공백포함 {bundle.telegraph.metrics.char_count_with_spaces}/280자 | 해시태그 {bundle.telegraph.metrics.hashtag_count}개 | 보정 {bundle.telegraph.metrics.repair_attempts}회",
                ),
            ]
            for platform_name, row_title, full_markdown, char_metric, metric_summary in platform_specs:
                row_info = self._insert_database_row(
                    database_id=database_id,
                    data_source_id=data_source_id,
                    file_upload_id=file_upload_id,
                    row_title=row_title,
                    platform_name=platform_name,
                    tone_code=bundle.tone_code,
                    topic=topic,
                    char_count=char_metric,
                    iso_timestamp=iso_timestamp,
                    full_markdown=full_markdown,
                    metric_summary=metric_summary,
                    visual_prompt=visual_prompt,
                )
                created_rows.append(row_info)
                if bundle.tone == "default":
                    pkey = platform_key_map.get(platform_name)
                    if pkey:
                        default_row_ids[pkey] = row_info["id"]

        state["default_row_ids"] = default_row_ids
        self._save_state(state)

        return {
            "notion_version_used": self.active_version,
            "page_id": page_id,
            "page_url": page_url,
            "database_id": database_id,
            "data_source_id": data_source_id,
            "file_upload_id": file_upload_id,
            "rows_created_count": len(created_rows),
            "rows": created_rows,
            "default_row_ids": default_row_ids,
        }

    def _build_ab_section_blocks(self, topic: str, ab_summary_lines: list[str]) -> list[dict[str, Any]]:
        summary_body = "\n".join(f"• {line}" for line in ab_summary_lines) if ab_summary_lines else (
            "• A/B 테스트 비활성 실행: 기본(v3) 최적 톤이 적재되었습니다."
        )
        return [
            _divider(),
            _heading_2("🧪 5. A/B 테스트 비교 결론"),
            _callout(
                f"주제: {topic}\n{summary_body}",
                emoji="🧪",
                color="purple_background",
            ),
        ]

    def _refresh_hero_image_and_ab_summary(
        self,
        *,
        page_id: str,
        state: dict[str, Any],
        file_upload_id: str,
        topic: str,
        timestamp_label: str,
        ab_summary_lines: list[str],
    ) -> None:
        """Update the hero image block and A/B summary callout on subsequent runs without losing the image."""
        old_img_id = state.get("hero_image_block_id")
        hero_heading_id = state.get("hero_heading_id")
        new_img_block = _image_upload_block(
            file_upload_id,
            caption=f"[{timestamp_label}] 주제: {topic}",
        )
        if hero_heading_id:
            inserted_id = ""
            # Notion 2026-12-01 uses position.after_block; older versions used top-level "after"
            for payload in (
                {
                    "position": {"type": "after_block", "after_block": {"id": hero_heading_id}},
                    "children": [new_img_block],
                },
                {
                    "after": hero_heading_id,
                    "children": [new_img_block],
                },
            ):
                try:
                    inserted = self._request("PATCH", f"/blocks/{page_id}/children", json_body=payload)
                    res = inserted.get("results") or []
                    if res:
                        inserted_id = res[0]["id"]
                        break
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Hero image insert payload attempt failed: %s", exc)

            if inserted_id:
                if old_img_id and old_img_id != inserted_id:
                    try:
                        self._request("DELETE", f"/blocks/{old_img_id}")
                    except Exception:  # noqa: BLE001
                        pass
                state["hero_image_block_id"] = inserted_id

        ab_callout_id = state.get("ab_callout_id")
        if ab_callout_id and ab_summary_lines:
            summary_body = "\n".join(f"• {line}" for line in ab_summary_lines)
            try:
                self._request(
                    "PATCH",
                    f"/blocks/{ab_callout_id}",
                    json_body={
                        "callout": {
                            "rich_text": _rich_text(f"주제: {topic}\n{summary_body}"),
                            "icon": {"type": "emoji", "emoji": "🧪"},
                            "color": "purple_background",
                        }
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not update A/B summary callout: %s", exc)
        self._save_state(state)

    def _insert_database_row(
        self,
        *,
        database_id: str,
        data_source_id: str | None,
        file_upload_id: str,
        row_title: str,
        platform_name: str,
        tone_code: str,
        topic: str,
        char_count: int,
        iso_timestamp: str,
        full_markdown: str,
        metric_summary: str,
        visual_prompt: str,
    ) -> dict[str, str]:
        """Insert a platform content row into the inline DB and populate its internal page blocks."""
        def build_payload(parent_obj: dict[str, Any], upload_id: str) -> dict[str, Any]:
            children_blocks: list[dict[str, Any]] = [
                _callout(f"✅ 자동 검증 통과 지표: {metric_summary}", emoji="✅", color="green_background"),
                _image_upload_block(upload_id, caption=f"대표 이미지 | Visual Prompt: {visual_prompt[:180]}..."),
                _divider(),
            ]
            children_blocks.extend(markdown_to_notion_blocks(full_markdown))
            return {
                "parent": parent_obj,
                "properties": {
                    "제목": {"title": _rich_text(row_title[:200])},
                    "플랫폼": {"select": {"name": platform_name}},
                    "톤버전": {"select": {"name": tone_code}},
                    "주제": {"rich_text": _rich_text(topic)},
                    "대표이미지": {
                        "files": [
                            {
                                "name": "hero_image.png",
                                "type": "file_upload",
                                "file_upload": {"id": upload_id},
                            }
                        ]
                    },
                    "글자수": {"number": char_count},
                    "생성일시": {"date": {"start": iso_timestamp}},
                },
                "children": children_blocks,
            }

        parent_candidates: list[dict[str, Any]] = []
        if data_source_id:
            parent_candidates.append({"type": "data_source_id", "data_source_id": data_source_id})
        parent_candidates.append({"type": "database_id", "database_id": database_id})

        active_upload_id = file_upload_id
        last_error: Exception | None = None
        for parent_obj in parent_candidates:
            try:
                created_page = self._request("POST", "/pages", json_body=build_payload(parent_obj, active_upload_id))
                return {
                    "id": created_page["id"],
                    "url": created_page.get("url", ""),
                    "platform": platform_name,
                    "tone": tone_code,
                }
            except RuntimeError as exc:
                err_msg = str(exc)
                # If Notion rejects reusing an already-attached file_upload_id, upload fresh bytes once and retry
                if "file_upload" in err_msg and self._last_png_bytes is not None:
                    logger.info("Re-uploading image for row attachment compatibility...")
                    active_upload_id = self.upload_image_direct(self._last_png_bytes, filename="hero_image.png")
                    try:
                        created_page = self._request(
                            "POST",
                            "/pages",
                            json_body=build_payload(parent_obj, active_upload_id),
                        )
                        return {
                            "id": created_page["id"],
                            "url": created_page.get("url", ""),
                            "platform": platform_name,
                            "tone": tone_code,
                        }
                    except Exception as retry_exc:  # noqa: BLE001
                        last_error = retry_exc
                        continue
                last_error = exc

        raise RuntimeError(f"Failed to insert row into Notion database: {last_error}")

    def _ensure_publish_properties(self, database_id: str, data_source_id: str | None = None) -> None:
        """Best-effort addition of 발행상태 and 발행URL columns to an existing inline database for backward compatibility."""
        publish_props = {
            "발행상태": {
                "select": {
                    "options": [
                        {"name": "미발행", "color": "default"},
                        {"name": "발행완료", "color": "green"},
                        {"name": "실패", "color": "red"},
                    ]
                }
            },
            "발행URL": {"url": {}},
        }
        if data_source_id:
            try:
                ds_obj = self._request("GET", f"/data_sources/{data_source_id}")
                existing = ds_obj.get("properties") or {}
                if "발행상태" not in existing or "발행URL" not in existing:
                    self._request("PATCH", f"/data_sources/{data_source_id}", json_body={"properties": publish_props})
                return
            except Exception as exc:  # noqa: BLE001
                logger.debug("Optional data_source publish schema update skipped: %s", exc)
        if database_id:
            try:
                self._request("PATCH", f"/databases/{database_id}", json_body={"properties": publish_props})
            except Exception as exc:  # noqa: BLE001
                logger.debug("Optional database publish schema update skipped: %s", exc)

    def update_row_publish_status(
        self,
        *,
        row_page_id: str,
        publish_status: str,
        published_url: str = "",
    ) -> bool:
        """Update 발행상태 and 발행URL on a Notion DB row after live social publishing (ignores errors safely)."""
        if not row_page_id:
            return False
        state = self._load_state()
        self._ensure_publish_properties(
            database_id=str(state.get("database_id") or ""),
            data_source_id=state.get("data_source_id"),
        )
        props: dict[str, Any] = {
            "발행상태": {"select": {"name": publish_status}},
            "발행URL": {"url": published_url or None},
        }
        try:
            self._request("PATCH", f"/pages/{row_page_id}", json_body={"properties": props})
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not sync publish status to Notion row %s (ignored): %s", row_page_id, exc)
            return False

