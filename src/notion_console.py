"""Notion Fixed Editor Console ('방식 A: 상단 고정 입력창 메뉴 화면') service.

Provides a persistent interactive authoring & publishing console pinned at the very top
of the Notion page:
  1. Fixed input containers for [Topic] and [Author Notes / Draft Ideas]
  2. Clickable Notion pill-button menu to fetch Gemini 3-channel drafts + 16:9 hero image
  3. Fixed editable preview containers for [Hero Image], [Google Blogger], [Instagram], [Telegra.ph]
  4. Clickable Notion pill-button menu for [Live 3-Channel Publish], [Save Draft Only],
     [Load Saved Draft], and [Clear Console]
"""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from src.config import NOTION_STATE_PATH, OUTPUT_DIR, RUNTIME_DIR, Settings, get_public_base_url
from src.gemini_service import (
    GeminiContentService,
    GeneratedImageResult,
    enforce_telegraph_hard_limit,
    extract_hashtags,
    optimize_png_bytes,
)
from src.notion_service import (
    NotionService,
    _divider,
    _heading_2,
    _heading_3,
    _image_upload_block,
    _paragraph,
    _rich_text,
    markdown_to_notion_blocks,
)
from src.publishers import PublishManager, PublishRequest

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
CONSOLE_HERO_PATH = RUNTIME_DIR / ".notion_console_hero.png"


def _hero_image_caption(hero: GeneratedImageResult, topic: str) -> str:
    """Build a Notion caption that records the actual image source and optional photo credit."""
    caption = f"대표 이미지 ({hero.width}x{hero.height}) · {hero.model_used} · 주제: {topic}"
    if hero.attribution:
        caption = f"{caption} · {hero.attribution}"
    return caption[:1900]
CONSOLE_DRAFTS_PATH = RUNTIME_DIR / ".notion_console_drafts.json"
PUBLISHED_STORIES_PATH = RUNTIME_DIR / ".published_stories.json"

CONSOLE_PAGE_TITLE = "My OmniPosting"
CONSOLE_DB_TITLE = "My OmniPosting — 데일리 발행 & 임시저장 아카이브"

TOPIC_HEADER = "✏️ [1단계] 오늘의 주제 입력창 (바로 아래 줄에 주제를 입력하세요)"
NOTES_HEADER = "💭 [1단계] 나의 생각 · 초안 메모 입력창 (선택 · 키워드나 생각을 적으면 내 논조를 살려 AI가 확장합니다)"
IMAGE_HEADER = "🖼️ [2단계] 대표 이미지 미리보기 & 직접 교체창 (내 사진을 쓰려면 기존 이미지를 지우고 이 박스 안에 이미지를 드래그하세요)"
BLOG_HEADER = "📝 [2단계 · 채널 1] 구글 블로그(Google Blogger) 원고 편집창 (첫 줄 제목 + 본문 직접 수정 가능)"
IG_HEADER = "📸 [2단계 · 채널 2] 인스타그램(Instagram) 캡션 · 해시태그 편집창 (직접 수정 가능)"
TG_HEADER = "⚡ [2단계 · 채널 3] Telegra.ph 인스턴트 브리핑 편집창 (첫 줄 제목 + 둘째 줄 280자 이내 요약)"

TOPIC_PLACEHOLDER = "여기에 오늘 다룰 주제를 입력하세요 (이 안내 문구를 지우고 작성하세요)"
NOTES_PLACEHOLDER = "선택 입력: 강조하고 싶은 나의 생각, 경험담, 핵심 키워드를 자유롭게 적어주세요 (비워두면 주제만으로 작성합니다)"
IMAGE_PLACEHOLDER = "(대기 중) 위 [✨ 1. Gemini 글·그림 가져오기] 버튼을 누르면 16:9 대표 이미지가 이곳에 채워집니다."
BLOG_PLACEHOLDER = "(대기 중) Gemini가 생성한 구글 블로그 제목과 본문(## 소제목 포함)이 이곳에 채워지며, 직접 타이핑하여 작성·수정할 수 있습니다."
IG_PLACEHOLDER = "(대기 중) Gemini가 생성한 인스타그램 감성 캡션(200~350자)과 해시태그 10개가 이곳에 채워집니다."
TG_PLACEHOLDER = "(대기 중) Gemini가 생성한 Telegra.ph 헤드라인과 280자 이내 핵심 브리핑이 이곳에 채워집니다."

ALL_PLACEHOLDERS = (
    TOPIC_PLACEHOLDER,
    NOTES_PLACEHOLDER,
    IMAGE_PLACEHOLDER,
    BLOG_PLACEHOLDER,
    IG_PLACEHOLDER,
    TG_PLACEHOLDER,
)


def _button_pill(label: str, url: str, color: str = "blue") -> dict[str, Any]:
    """Create a Notion pill-styled clickable button link using inline-code + color + link."""
    return {
        "type": "text",
        "text": {"content": label, "link": {"url": url}},
        "annotations": {
            "bold": True,
            "italic": False,
            "strikethrough": False,
            "underline": False,
            "code": True,
            "color": color,
        },
    }


def _plain_span(content: str, bold: bool = False, color: str = "default") -> dict[str, Any]:
    return {
        "type": "text",
        "text": {"content": content},
        "annotations": {
            "bold": bold,
            "italic": False,
            "strikethrough": False,
            "underline": False,
            "code": False,
            "color": color,
        },
    }


def _container_callout(
    header_text: str,
    children: list[dict[str, Any]],
    *,
    emoji: str,
    color: str = "gray_background",
) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "callout",
        "callout": {
            "rich_text": [_plain_span(header_text, bold=True)],
            "icon": {"type": "emoji", "emoji": emoji},
            "color": color,
            "children": children,
        },
    }


class NotionConsoleService:
    """Manages the fixed top-of-page authoring & 3-channel publishing menu screen inside Notion."""

    def __init__(
        self,
        settings: Settings,
        *,
        base_url: str | None = None,
        state_path: Path = NOTION_STATE_PATH,
    ) -> None:
        self.settings = settings
        self.base_url = (base_url or get_public_base_url()).rstrip("/")
        self.state_path = state_path
        self.notion = NotionService(settings, state_path=state_path)

    def _build_menu_bar_1_rich_text(self) -> list[dict[str, Any]]:
        return [
            _plain_span("AI 작성 메뉴  👉  ", bold=True),
            _button_pill(
                " ✨ 1. Gemini 글·그림 가져오기 ",
                f"{self.base_url}/notion-console?action=generate",
                color="blue",
            ),
            _plain_span("   "),
            _button_pill(
                " 📂 임시저장 글 불러오기 ",
                f"{self.base_url}/notion-console?action=drafts",
                color="purple",
            ),
            _plain_span("   "),
            _button_pill(
                " 🧹 입력창 전체 비우기 ",
                f"{self.base_url}/notion-console?action=reset",
                color="gray",
            ),
        ]

    def _build_menu_bar_2_rich_text(self) -> list[dict[str, Any]]:
        return [
            _plain_span("배포 · 보관 메뉴  👉  ", bold=True),
            _button_pill(
                " 🚀 2. 3개 블로그 실시간 배포하기 (LIVE) ",
                f"{self.base_url}/notion-console?action=publish",
                color="green",
            ),
            _plain_span("   "),
            _button_pill(
                " 💾 임시저장만 하기 (배포 없이 표에 보관) ",
                f"{self.base_url}/notion-console?action=save_draft",
                color="orange",
            ),
        ]

    def _block_is_alive(self, block_id: str) -> bool:
        if not block_id:
            return False
        try:
            blk = self.notion._request("GET", f"/blocks/{block_id}")
            return not (blk.get("archived") or blk.get("in_trash"))
        except Exception as exc:  # noqa: BLE001
            if "429" in str(exc) or "rate_limited" in str(exc):
                return True
            return False

    def _page_is_alive(self, page_id: str) -> tuple[bool, str]:
        if not page_id:
            return False, ""
        try:
            pg = self.notion._request("GET", f"/pages/{page_id}")
            if pg.get("archived") or pg.get("in_trash"):
                return False, ""
            return True, pg.get("url", "")
        except Exception as exc:  # noqa: BLE001
            if "429" in str(exc) or "rate_limited" in str(exc):
                return True, ""
            return False, ""

    def _list_block_children(self, block_id: str) -> list[dict[str, Any]]:
        """Return every child block, following Notion pagination."""
        children: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            path = f"/blocks/{block_id}/children?page_size=100"
            if cursor:
                path += f"&start_cursor={cursor}"
            resp = self.notion._request("GET", path)
            children.extend(resp.get("results") or [])
            if not resp.get("has_more"):
                break
            cursor = resp.get("next_cursor")
            if not cursor:
                break
        return children

    @staticmethod
    def _block_plain_text(block: dict[str, Any]) -> str:
        btype = str(block.get("type") or "")
        payload = block.get(btype) or {}
        if btype == "child_database":
            return str(payload.get("title") or "")
        rich = payload.get("rich_text") or payload.get("title") or []
        if isinstance(rich, list):
            return "".join(str(item.get("plain_text") or "") for item in rich)
        return str(rich or "")

    def _untrash_block(self, block_id: str) -> bool:
        if not block_id:
            return False
        try:
            restored = self.notion._request("PATCH", f"/blocks/{block_id}", json_body={"in_trash": False})
            return not (restored.get("archived") or restored.get("in_trash"))
        except Exception:  # noqa: BLE001
            try:
                restored = self.notion._request("PATCH", f"/blocks/{block_id}", json_body={"archived": False})
                return not (restored.get("archived") or restored.get("in_trash"))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not restore Notion block %s: %s", block_id, exc)
                return False

    def _untrash_database(self, database_id: str) -> bool:
        if not database_id:
            return False
        try:
            restored = self.notion._request("PATCH", f"/databases/{database_id}", json_body={"in_trash": False})
            return not (restored.get("archived") or restored.get("in_trash"))
        except Exception:  # noqa: BLE001
            try:
                restored = self.notion._request("PATCH", f"/databases/{database_id}", json_body={"archived": False})
                return not (restored.get("archived") or restored.get("in_trash"))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not restore Notion database %s: %s", database_id, exc)
                return False

    def _restore_cached_console_artifacts(self, console_state: dict[str, Any]) -> None:
        """Untrash previously known console blocks and archive DB when local IDs still exist."""
        block_keys = (
            "heading_id",
            "status_box_id",
            "topic_box_id",
            "notes_box_id",
            "menu_bar_1_id",
            "image_box_id",
            "blog_box_id",
            "ig_box_id",
            "tg_box_id",
            "menu_bar_2_id",
            "divider_id",
            "history_heading_id",
        )
        for key in block_keys:
            block_id = str(console_state.get(key) or "")
            if block_id and not self._block_is_alive(block_id):
                self._untrash_block(block_id)
        db_id = str(console_state.get("console_database_id") or "")
        if db_id:
            alive, _ = self.notion._verify_existing_database(db_id)
            if not alive:
                self._untrash_database(db_id)

    def _database_row_count(self, data_source_id: str | None) -> int:
        if not data_source_id:
            return 0
        try:
            query = self.notion._request(
                "POST",
                f"/data_sources/{data_source_id}/query",
                json_body={"page_size": 100},
            )
            results = query.get("results") or []
            extra = 1 if query.get("has_more") else 0
            return len(results) + extra
        except Exception:  # noqa: BLE001
            return 0

    def _resolve_database_ids(self, database_id: str) -> tuple[str, str | None]:
        alive, ds_id = self.notion._verify_existing_database(database_id)
        if not alive:
            if not self._untrash_database(database_id):
                return "", None
            alive, ds_id = self.notion._verify_existing_database(database_id)
            if not alive:
                return "", None
        if not ds_id:
            try:
                refreshed = self.notion._request("GET", f"/databases/{database_id}")
                ds_list = refreshed.get("data_sources") or []
                if ds_list:
                    ds_id = ds_list[0]["id"]
            except Exception:  # noqa: BLE001
                ds_id = None
        return database_id, ds_id

    def _discover_console_layouts(self, children: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Find one or more generated My OmniPosting editor layouts in page children."""
        layouts: list[dict[str, Any]] = []
        idx = 0
        while idx < len(children):
            block = children[idx]
            text = self._block_plain_text(block)
            if block.get("type") != "heading_2" or "데일리 콘텐츠 작성" not in text:
                idx += 1
                continue

            end = idx + 1
            while end < len(children):
                nxt = children[end]
                if nxt.get("type") == "heading_2" and "데일리 콘텐츠 작성" in self._block_plain_text(nxt):
                    break
                end += 1
            window = children[idx:end]
            layout: dict[str, Any] = {"heading_id": block["id"], "_block_ids": []}
            callouts = [item for item in window[1:] if item.get("type") == "callout"]
            previous = children[idx - 1] if idx > 0 else None
            if previous and previous.get("type") == "callout":
                prev_text = self._block_plain_text(previous)
                if "준비 완료" in prev_text or prev_text.startswith("🟢") or prev_text.startswith("✍️") or prev_text.startswith("🚀"):
                    callouts = [previous, *callouts]
                    layout["_block_ids"].append(previous["id"])
            if len(callouts) < 8:
                idx += 1
                continue

            layout["status_box_id"] = callouts[0]["id"]
            layout["topic_box_id"] = callouts[1]["id"]
            layout["notes_box_id"] = callouts[2]["id"]
            layout["menu_bar_1_id"] = callouts[3]["id"]
            layout["image_box_id"] = callouts[4]["id"]
            layout["blog_box_id"] = callouts[5]["id"]
            layout["ig_box_id"] = callouts[6]["id"]
            layout["tg_box_id"] = callouts[7]["id"]
            if len(callouts) >= 9:
                layout["menu_bar_2_id"] = callouts[8]["id"]

            for item in window:
                layout["_block_ids"].append(item["id"])
                item_text = self._block_plain_text(item)
                if item.get("type") == "divider" and "divider_id" not in layout:
                    layout["divider_id"] = item["id"]
                if item.get("type") == "heading_2" and "누적 발행" in item_text:
                    layout["history_heading_id"] = item["id"]
                if item.get("type") == "child_database" and CONSOLE_DB_TITLE in item_text:
                    layout["console_database_id"] = item["id"]

            required = (
                "status_box_id",
                "topic_box_id",
                "notes_box_id",
                "menu_bar_1_id",
                "image_box_id",
                "blog_box_id",
                "ig_box_id",
                "tg_box_id",
                "menu_bar_2_id",
            )
            if all(layout.get(key) for key in required):
                layouts.append(layout)
            idx += 1
        return layouts

    def _pick_best_console_layout(self, layouts: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not layouts:
            return None
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for order, layout in enumerate(layouts):
            db_id = str(layout.get("console_database_id") or "")
            ds_id = None
            row_count = 0
            if db_id:
                resolved_db, ds_id = self._resolve_database_ids(db_id)
                layout["console_database_id"] = resolved_db or db_id
                layout["console_data_source_id"] = ds_id
                row_count = self._database_row_count(ds_id)
            scored.append((row_count, order, layout))
        # Prefer richer archives, then the earliest complete layout so a fresh rebuild does not replace the original desk.
        scored.sort(key=lambda item: (item[0], -item[1]), reverse=True)
        chosen = scored[0][2]
        richest_db = ""
        richest_ds = None
        richest_rows = -1
        for layout in layouts:
            db_id = str(layout.get("console_database_id") or "")
            ds_id = layout.get("console_data_source_id")
            rows = self._database_row_count(ds_id) if ds_id else 0
            if db_id and rows > richest_rows:
                richest_rows = rows
                richest_db = db_id
                richest_ds = ds_id
        if richest_db and richest_rows > self._database_row_count(chosen.get("console_data_source_id")):
            chosen["console_database_id"] = richest_db
            chosen["console_data_source_id"] = richest_ds
        return chosen

    def _recover_console_state_from_page(
        self,
        page_id: str,
        *,
        page_url: str = "",
        parent_mode: str = "root_page",
        cached_state: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Rebuild console IDs from the live Notion page instead of creating a new layout."""
        alive, live_url = self._page_is_alive(page_id)
        if not alive:
            if cached_state:
                self._restore_cached_console_artifacts(cached_state)
            alive, live_url = self._page_is_alive(page_id)
            if not alive:
                return None

        if cached_state:
            self._restore_cached_console_artifacts(cached_state)

        children = self._list_block_children(page_id)
        layouts = self._discover_console_layouts(children)
        chosen = self._pick_best_console_layout(layouts)
        if cached_state:
            cached_heading = str(cached_state.get("heading_id") or "")
            cached_status = str(cached_state.get("status_box_id") or "")
            for layout in layouts:
                if layout.get("heading_id") == cached_heading or layout.get("status_box_id") == cached_status:
                    chosen = layout
                    break
        if not chosen:
            return None

        richest_db = str(chosen.get("console_database_id") or "")
        richest_ds = chosen.get("console_data_source_id")
        richest_rows = self._database_row_count(richest_ds) if richest_ds else -1
        for item in children:
            if item.get("type") != "child_database":
                continue
            if CONSOLE_DB_TITLE not in self._block_plain_text(item):
                continue
            db_id, ds_id = self._resolve_database_ids(item["id"])
            rows = self._database_row_count(ds_id)
            if db_id and rows > richest_rows:
                richest_db, richest_ds, richest_rows = db_id, ds_id, rows
        if cached_state and cached_state.get("console_database_id"):
            cached_db, cached_ds = self._resolve_database_ids(str(cached_state["console_database_id"]))
            if cached_db:
                richest_db, richest_ds = cached_db, cached_ds
        if richest_db:
            chosen["console_database_id"] = richest_db
            chosen["console_data_source_id"] = richest_ds

        image_children = self._list_block_children(chosen["image_box_id"])
        image_blocks = [item for item in image_children if item.get("type") == "image"]
        generated_image_block_id = image_blocks[-1]["id"] if image_blocks else ""

        recovered = {
            "console_page_id": page_id,
            "console_page_url": page_url or live_url,
            "parent_mode": parent_mode,
            "console_database_id": chosen.get("console_database_id") or "",
            "console_data_source_id": chosen.get("console_data_source_id"),
            "heading_id": chosen.get("heading_id") or "",
            "status_box_id": chosen["status_box_id"],
            "topic_box_id": chosen["topic_box_id"],
            "notes_box_id": chosen["notes_box_id"],
            "menu_bar_1_id": chosen["menu_bar_1_id"],
            "image_box_id": chosen["image_box_id"],
            "blog_box_id": chosen["blog_box_id"],
            "ig_box_id": chosen["ig_box_id"],
            "tg_box_id": chosen["tg_box_id"],
            "menu_bar_2_id": chosen["menu_bar_2_id"],
            "divider_id": chosen.get("divider_id") or "",
            "history_heading_id": chosen.get("history_heading_id") or "",
            "active_draft_id": (cached_state or {}).get("active_draft_id") or "",
            "active_row_ids": (cached_state or {}).get("active_row_ids") or {},
            "generated_image_block_id": generated_image_block_id,
            "visual_prompt": (cached_state or {}).get("visual_prompt") or "",
        }
        self._dedupe_console_layouts(page_id, layouts, chosen)
        self._refresh_console_menu_links(recovered)
        logger.info(
            "Recovered Notion console state from existing page %s (database=%s)",
            page_id,
            recovered.get("console_database_id"),
        )
        return recovered

    def _dedupe_console_layouts(
        self,
        page_id: str,
        layouts: list[dict[str, Any]],
        keep: dict[str, Any],
    ) -> None:
        """Archive duplicate generated console copies left by earlier stateless rebuilds."""
        keep_ids = set(keep.get("_block_ids") or [])
        keep_ids.update(
            str(keep.get(key) or "")
            for key in (
                "heading_id",
                "status_box_id",
                "topic_box_id",
                "notes_box_id",
                "menu_bar_1_id",
                "image_box_id",
                "blog_box_id",
                "ig_box_id",
                "tg_box_id",
                "menu_bar_2_id",
                "divider_id",
                "history_heading_id",
                "console_database_id",
            )
        )
        for layout in layouts:
            if layout is keep or layout.get("heading_id") == keep.get("heading_id"):
                continue
            for block_id in layout.get("_block_ids") or []:
                if not block_id or block_id in keep_ids:
                    continue
                try:
                    self.notion._request("DELETE", f"/blocks/{block_id}")
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Duplicate console block cleanup skipped for %s: %s", block_id, exc)

        keep_db = str(keep.get("console_database_id") or "")
        for child in self._list_block_children(page_id):
            if child.get("type") != "child_database":
                continue
            db_id = child["id"]
            if db_id == keep_db or CONSOLE_DB_TITLE not in self._block_plain_text(child):
                continue
            _, ds_id = self._resolve_database_ids(db_id)
            if self._database_row_count(ds_id) > 0:
                continue
            try:
                self.notion._request("DELETE", f"/blocks/{db_id}")
            except Exception as exc:  # noqa: BLE001
                logger.debug("Empty duplicate archive DB cleanup skipped for %s: %s", db_id, exc)
        logger.info("Checked duplicate console layouts on page %s", page_id)

    def _refresh_console_menu_links(self, console_state: dict[str, Any]) -> None:
        """Rewrite Notion pill-button URLs so they point at the current public studio origin."""
        updates = (
            ("menu_bar_1_id", self._build_menu_bar_1_rich_text()),
            ("menu_bar_2_id", self._build_menu_bar_2_rich_text()),
        )
        for key, rich_text in updates:
            block_id = str(console_state.get(key) or "")
            if not block_id:
                continue
            try:
                current = self.notion._request("GET", f"/blocks/{block_id}")
                existing = "".join(
                    str(item.get("href") or ((item.get("text") or {}).get("link") or {}).get("url") or "")
                    for item in ((current.get("callout") or {}).get("rich_text") or [])
                )
                local_origin = "127.0.0.1:8000" in self.base_url
                if local_origin and "127.0.0.1:8000" in existing:
                    continue
                if (not local_origin) and self.base_url in existing and "127.0.0.1:8000" not in existing:
                    continue
                self.notion._request(
                    "PATCH",
                    f"/blocks/{block_id}",
                    json_body={"callout": {"rich_text": rich_text}},
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Console menu link refresh skipped for %s: %s", block_id, exc)

    def _create_dedicated_console_page(self) -> tuple[str, str, str]:
        """Configure user's top-level root page if NOTION_CONSOLE_PAGE_ID is set, else create 'My OmniPosting'."""
        title_prop = {"title": {"title": _rich_text(CONSOLE_PAGE_TITLE)}}
        icon_obj = {"type": "emoji", "emoji": "🎛️"}

        # Attempt 0: Dedicated root page provided in NOTION_CONSOLE_PAGE_ID
        configured_id = (self.settings.notion_console_page_id or "").strip()
        if configured_id:
            updated = self.notion._request(
                "PATCH",
                f"/pages/{configured_id}",
                json_body={
                    "icon": icon_obj,
                    "properties": title_prop,
                },
            )
            # Never wipe an existing console page. Missing local state is recovered from live children.
            return updated["id"], updated.get("url", ""), "root_page"

        # Attempt 1: workspace root page
        try:
            created = self.notion._request(
                "POST",
                "/pages",
                json_body={
                    "parent": {"type": "workspace", "workspace": True},
                    "icon": icon_obj,
                    "properties": title_prop,
                },
            )
            return created["id"], created.get("url", ""), "workspace"
        except Exception:  # noqa: BLE001
            pass

        # Attempt 2: subpage under configured NOTION_PAGE_ID (user can drag to sidebar root anytime; page_id persists)
        created = self.notion._request(
            "POST",
            "/pages",
            json_body={
                "parent": {"type": "page_id", "page_id": self.settings.notion_page_id},
                "icon": icon_obj,
                "properties": title_prop,
            },
        )
        return created["id"], created.get("url", ""), "subpage"

    def _create_console_inline_database(self, console_page_id: str) -> tuple[str, str | None]:
        """Create a dedicated inline archive & draft history database inside 'My OmniPosting'."""
        props = {
            "제목": {"title": {}},
            "플랫폼": {
                "select": {
                    "options": [
                        {"name": "구글 블로그", "color": "green"},
                        {"name": "인스타그램", "color": "pink"},
                        {"name": "Telegra.ph", "color": "blue"},
                    ]
                }
            },
            "톤버전": {
                "select": {
                    "options": [
                        {"name": "에디터작성", "color": "blue"},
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
                        {"name": "발행완료", "color": "green"},
                        {"name": "임시저장", "color": "yellow"},
                        {"name": "미발행", "color": "default"},
                        {"name": "실패", "color": "red"},
                    ]
                }
            },
            "발행URL": {"url": {}},
        }
        title_rt = _rich_text(CONSOLE_DB_TITLE)
        try:
            db_resp = self.notion._request(
                "POST",
                "/databases",
                json_body={
                    "parent": {"type": "page_id", "page_id": console_page_id},
                    "title": title_rt,
                    "is_inline": True,
                    "initial_data_source": {"properties": props},
                },
            )
        except RuntimeError:
            db_resp = self.notion._request(
                "POST",
                "/databases",
                json_body={
                    "parent": {"type": "page_id", "page_id": console_page_id},
                    "title": title_rt,
                    "is_inline": True,
                    "properties": props,
                },
            )
        db_id = db_resp["id"]
        ds_list = db_resp.get("data_sources") or []
        ds_id = ds_list[0]["id"] if ds_list else None
        if not ds_id:
            refreshed = self.notion._request("GET", f"/databases/{db_id}")
            ds_list = refreshed.get("data_sources") or []
            if ds_list:
                ds_id = ds_list[0]["id"]
        if ds_id:
            try:
                ds_obj = self.notion._request("GET", f"/data_sources/{ds_id}")
                if "플랫폼" not in (ds_obj.get("properties") or {}):
                    self.notion._request("PATCH", f"/data_sources/{ds_id}", json_body={"properties": props})
            except Exception:  # noqa: BLE001
                pass
        return db_id, ds_id

    def ensure_console_layout(self) -> dict[str, Any]:
        """Ensure the dedicated 'My OmniPosting' Notion page, fixed editor console, and archive DB exist."""
        state = self.notion._load_state()
        console_state = state.get("my_omniposting") or {}
        cached_db_alive = False
        if console_state.get("console_database_id"):
            cached_db_alive, cached_ds = self.notion._verify_existing_database(str(console_state["console_database_id"]))
            if cached_db_alive and cached_ds and not console_state.get("console_data_source_id"):
                console_state["console_data_source_id"] = cached_ds
        page_alive = bool(console_state.get("console_page_id")) and self._page_is_alive(console_state["console_page_id"])[0]
        status_alive = self._block_is_alive(str(console_state.get("status_box_id") or ""))
        duplicate_layouts = False
        if page_alive:
            duplicate_layouts = len(self._discover_console_layouts(self._list_block_children(console_state["console_page_id"]))) > 1
        if page_alive and status_alive and cached_db_alive and not duplicate_layouts:
            self._refresh_console_menu_links(console_state)
            return console_state

        candidate_page_id = (
            str(console_state.get("console_page_id") or "").strip()
            or (self.settings.notion_console_page_id or "").strip()
        )
        if candidate_page_id:
            recovered = self._recover_console_state_from_page(
                candidate_page_id,
                page_url=str(console_state.get("console_page_url") or ""),
                parent_mode=str(console_state.get("parent_mode") or "root_page"),
                cached_state=console_state or None,
            )
            if recovered:
                if not recovered.get("console_database_id"):
                    db_id, ds_id = self._create_console_inline_database(candidate_page_id)
                    recovered["console_database_id"] = db_id
                    recovered["console_data_source_id"] = ds_id
                state["my_omniposting"] = recovered
                self.notion._save_state(state)
                return recovered

        console_page_id, console_page_url, parent_mode = self._create_dedicated_console_page()
        existing_children = self._list_block_children(console_page_id)
        if existing_children:
            recovered = self._recover_console_state_from_page(
                console_page_id,
                page_url=console_page_url,
                parent_mode=parent_mode,
                cached_state=console_state or None,
            )
            if recovered:
                if not recovered.get("console_database_id"):
                    db_id, ds_id = self._create_console_inline_database(console_page_id)
                    recovered["console_database_id"] = db_id
                    recovered["console_data_source_id"] = ds_id
                state["my_omniposting"] = recovered
                self.notion._save_state(state)
                return recovered
            logger.warning(
                "Console page %s already has content that could not be mapped; appending a fresh editor layout.",
                console_page_id,
            )
        now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

        console_blocks: list[dict[str, Any]] = [
            _heading_2("🎛️ 데일리 콘텐츠 작성 & 3개 블로그 원클릭 배포 데스크"),
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "rich_text": _rich_text(
                        f"🟢 준비 완료 ({now_str}) — 아래 고정 입력창에 오늘의 주제와 생각을 적고 "
                        "[✨ 1. Gemini 글·그림 가져오기] → 문장 다듬기 → [🚀 2. 3개 블로그 실시간 배포하기]를 클릭하세요!"
                    ),
                    "icon": {"type": "emoji", "emoji": "🎛️"},
                    "color": "blue_background",
                },
            },
            _container_callout(
                TOPIC_HEADER,
                [_paragraph(TOPIC_PLACEHOLDER)],
                emoji="✏️",
                color="yellow_background",
            ),
            _container_callout(
                NOTES_HEADER,
                [_paragraph(NOTES_PLACEHOLDER)],
                emoji="💭",
                color="gray_background",
            ),
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "rich_text": self._build_menu_bar_1_rich_text(),
                    "icon": {"type": "emoji", "emoji": "🪄"},
                    "color": "blue_background",
                },
            },
            _container_callout(
                IMAGE_HEADER,
                [_paragraph(IMAGE_PLACEHOLDER)],
                emoji="🖼️",
                color="default",
            ),
            _container_callout(
                BLOG_HEADER,
                [_paragraph(BLOG_PLACEHOLDER)],
                emoji="📝",
                color="default",
            ),
            _container_callout(
                IG_HEADER,
                [_paragraph(IG_PLACEHOLDER)],
                emoji="📸",
                color="default",
            ),
            _container_callout(
                TG_HEADER,
                [_paragraph(TG_PLACEHOLDER)],
                emoji="⚡",
                color="default",
            ),
            {
                "object": "block",
                "type": "callout",
                "callout": {
                    "rich_text": self._build_menu_bar_2_rich_text(),
                    "icon": {"type": "emoji", "emoji": "🚀"},
                    "color": "green_background",
                },
            },
            _divider(),
            _heading_2("📚 나의 누적 발행 · 임시저장 히스토리"),
        ]

        resp = self.notion._request(
            "PATCH",
            f"/blocks/{console_page_id}/children",
            json_body={"children": console_blocks},
        )
        created = resp.get("results") or []
        console_db_id, console_ds_id = self._create_console_inline_database(console_page_id)

        console_state = {
            "console_page_id": console_page_id,
            "console_page_url": console_page_url,
            "parent_mode": parent_mode,
            "console_database_id": console_db_id,
            "console_data_source_id": console_ds_id,
            "heading_id": created[0]["id"],
            "status_box_id": created[1]["id"],
            "topic_box_id": created[2]["id"],
            "notes_box_id": created[3]["id"],
            "menu_bar_1_id": created[4]["id"],
            "image_box_id": created[5]["id"],
            "blog_box_id": created[6]["id"],
            "ig_box_id": created[7]["id"],
            "tg_box_id": created[8]["id"],
            "menu_bar_2_id": created[9]["id"],
            "divider_id": created[10]["id"],
            "history_heading_id": created[11]["id"],
            "active_draft_id": "",
            "active_row_ids": {},
            "generated_image_block_id": "",
            "visual_prompt": "",
        }
        state["my_omniposting"] = console_state
        self.notion._save_state(state)
        return console_state

    def _ensure_draft_status_option(self, state: dict[str, Any]) -> None:
        """Ensure 발행상태 select property includes 임시저장 alongside 미발행/발행완료/실패."""
        ds_id = state.get("data_source_id")
        if not ds_id:
            return
        try:
            self.notion._request(
                "PATCH",
                f"/data_sources/{ds_id}",
                json_body={
                    "properties": {
                        "발행상태": {
                            "select": {
                                "options": [
                                    {"name": "미발행", "color": "default"},
                                    {"name": "임시저장", "color": "yellow"},
                                    {"name": "발행완료", "color": "green"},
                                    {"name": "실패", "color": "red"},
                                ]
                            }
                        },
                        "톤버전": {
                            "select": {
                                "options": [
                                    {"name": "기본(v3)", "color": "purple"},
                                    {"name": "에디터작성", "color": "blue"},
                                    {"name": "A_친근함", "color": "yellow"},
                                    {"name": "B_전문적", "color": "gray"},
                                ]
                            }
                        },
                    }
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Optional draft select option update skipped: %s", exc)

    def _update_status_banner(
        self,
        status_box_id: str,
        message: str,
        *,
        emoji: str = "🎛️",
        color: str = "blue_background",
        links: list[tuple[str, str]] | None = None,
    ) -> None:
        rt: list[dict[str, Any]] = _rich_text(message)
        if links:
            rt.append(_plain_span("\n🔗 방금 발행된 공개 게시물 바로가기: ", bold=True))
            for idx, (label, url) in enumerate(links):
                if idx > 0:
                    rt.append(_plain_span("  ·  "))
                rt.append(_button_pill(f" {label} ↗ ", url, color="green"))
        self.notion._request(
            "PATCH",
            f"/blocks/{status_box_id}",
            json_body={
                "callout": {
                    "rich_text": rt,
                    "icon": {"type": "emoji", "emoji": emoji},
                    "color": color,
                }
            },
        )

    def _replace_box_children(self, box_id: str, new_children: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Replace all child blocks inside a fixed container Callout without deleting the container itself."""
        existing = self.notion._request("GET", f"/blocks/{box_id}/children?page_size=100").get("results") or []
        for child in existing:
            try:
                self.notion._request("DELETE", f"/blocks/{child['id']}")
            except Exception:  # noqa: BLE001
                pass

        inserted_results: list[dict[str, Any]] = []
        # Notion allows up to 100 children per append request
        for start in range(0, len(new_children), 80):
            chunk = new_children[start : start + 80]
            appended = self.notion._request(
                "PATCH",
                f"/blocks/{box_id}/children",
                json_body={"children": chunk},
            )
            inserted_results.extend(appended.get("results") or [])
        return inserted_results

    @staticmethod
    def _clean_placeholder_text(raw: str) -> str:
        cleaned = raw
        for ph in ALL_PLACEHOLDERS:
            cleaned = cleaned.replace(ph, "")
        return cleaned.strip()

    def _extract_container_markdown_lines(self, box_id: str, expected_header: str) -> list[str]:
        """Read user text from both any extra lines on the callout header and all nested child blocks."""
        lines: list[str] = []
        parent_blk = self.notion._request("GET", f"/blocks/{box_id}")
        header_txt = "".join(t.get("plain_text", "") for t in parent_blk.get("callout", {}).get("rich_text", []))
        if header_txt.startswith(expected_header):
            extra_header = header_txt[len(expected_header) :].strip()
        elif expected_header.split("(")[0].strip() in header_txt:
            # User kept partial header; ignore header line unless multiline
            parts = header_txt.splitlines()
            extra_header = "\n".join(parts[1:]).strip() if len(parts) > 1 else ""
        else:
            extra_header = header_txt.strip()

        extra_header = self._clean_placeholder_text(extra_header)
        if extra_header:
            lines.append(extra_header)

        children = self.notion._request("GET", f"/blocks/{box_id}/children?page_size=100").get("results") or []
        for child in children:
            btype = child.get("type", "")
            payload = child.get(btype) or {}
            txt = "".join(t.get("plain_text", "") for t in payload.get("rich_text", []))
            txt = self._clean_placeholder_text(txt)
            if not txt:
                continue
            if btype == "heading_1":
                lines.append(f"# {txt}")
            elif btype in ("heading_2", "heading_3"):
                lines.append(f"## {txt}")
            elif btype == "bulleted_list_item":
                lines.append(f"- {txt}")
            elif btype == "numbered_list_item":
                lines.append(f"1. {txt}")
            else:
                lines.append(txt)
        return lines

    def read_console_snapshot(self) -> dict[str, Any]:
        """Read current topic, author notes, edited 3-channel drafts, and image from Notion top console."""
        cstate = self.ensure_console_layout()

        topic_lines = self._extract_container_markdown_lines(cstate["topic_box_id"], TOPIC_HEADER)
        topic = " ".join(line.lstrip("#").strip() for line in topic_lines if line.strip()).strip()

        notes_lines = self._extract_container_markdown_lines(cstate["notes_box_id"], NOTES_HEADER)
        user_notes = "\n".join(notes_lines).strip()

        blog_lines = self._extract_container_markdown_lines(cstate["blog_box_id"], BLOG_HEADER)
        blog_title = ""
        blog_body = ""
        if blog_lines:
            blog_title = blog_lines[0].lstrip("#").strip()
            body_lines = blog_lines[1:]
            blog_body = "\n\n".join(body_lines).strip()

        ig_lines = self._extract_container_markdown_lines(cstate["ig_box_id"], IG_HEADER)
        instagram_text = "\n\n".join(ig_lines).strip()

        tg_lines = self._extract_container_markdown_lines(cstate["tg_box_id"], TG_HEADER)
        tg_title = ""
        tg_text = ""
        if len(tg_lines) >= 2:
            tg_title = tg_lines[0].lstrip("#").strip()
            tg_text = " ".join(ln.strip() for ln in tg_lines[1:] if ln.strip()).strip()
        elif len(tg_lines) == 1:
            tg_title = f"{topic or blog_title or 'OmniPost'} — 핵심 브리핑"
            tg_text = tg_lines[0].lstrip("#").strip()

        # Check if user dragged/dropped a custom image into image_box_id
        image_path = self._resolve_console_image(cstate)

        return {
            "topic": topic,
            "user_notes": user_notes,
            "blog_title": blog_title,
            "blog_body": blog_body,
            "instagram_text": instagram_text,
            "telegraph_title": tg_title,
            "telegraph_text": tg_text,
            "image_path": str(image_path) if image_path else "",
        }

    def _resolve_console_image(self, cstate: dict[str, Any]) -> Path | None:
        """Detect user-replaced image block in Notion or return active generated console hero PNG."""
        children = (
            self.notion._request("GET", f"/blocks/{cstate['image_box_id']}/children?page_size=20").get("results")
            or []
        )
        img_blocks = [b for b in children if b.get("type") == "image"]
        if img_blocks:
            latest_img_blk = img_blocks[-1]
            blk_id = latest_img_blk["id"]
            if blk_id != cstate.get("generated_image_block_id") or not CONSOLE_HERO_PATH.exists():
                img_obj = latest_img_blk.get("image") or {}
                img_type = img_obj.get("type")
                download_url = ""
                if img_type == "file":
                    download_url = (img_obj.get("file") or {}).get("url", "")
                elif img_type == "external":
                    download_url = (img_obj.get("external") or {}).get("url", "")
                if download_url:
                    try:
                        raw_dl = requests.get(download_url, timeout=30).content
                        high_png, _, _, _ = optimize_png_bytes(raw_dl)
                        CONSOLE_HERO_PATH.write_bytes(high_png)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Failed to download user custom Notion image: %s", exc)

        if CONSOLE_HERO_PATH.exists():
            return CONSOLE_HERO_PATH
        default_hero = OUTPUT_DIR / "대표이미지.png"
        if default_hero.exists():
            return default_hero
        return None

    def generate_into_console(
        self,
        *,
        override_topic: str = "",
        override_notes: str = "",
    ) -> dict[str, Any]:
        """Step 1 Action: Read Topic + Author Notes from Notion -> Generate via Gemini -> Populate Notion Console."""
        cstate = self.ensure_console_layout()
        snap = self.read_console_snapshot()
        topic = (override_topic or snap["topic"]).strip()
        user_notes = (override_notes if override_notes else snap["user_notes"]).strip()

        if not topic:
            raise ValueError(
                "Notion 상단의 '✏️ 오늘의 주제 입력창'이 비어 있습니다. "
                "먼저 오늘 다룰 주제를 한 줄 입력한 뒤 다시 클릭해 주세요!"
            )

        now_str = datetime.now(KST).strftime("%H:%M:%S")
        self._update_status_banner(
            cstate["status_box_id"],
            f"⏳ [{now_str}] Gemini AI가 '{topic}' 주제로 3채널 원고와 16:9 대표 이미지를 생성하고 있습니다...",
            emoji="🤖",
            color="yellow_background",
        )

        # Ensure topic/notes boxes reflect override if passed from web modal
        if override_topic:
            self._replace_box_children(cstate["topic_box_id"], [_paragraph(topic)])
        if override_notes:
            self._replace_box_children(cstate["notes_box_id"], [_paragraph(user_notes)])

        gemini = GeminiContentService(self.settings)
        bundle = gemini.generate_platform_bundle(topic=topic, tone="default", user_notes=user_notes)
        hero = gemini.generate_hero_image(topic=topic, user_notes=user_notes)

        CONSOLE_HERO_PATH.write_bytes(hero.png_bytes)
        file_upload_id = self.notion.upload_image_direct(hero.notion_png_bytes, filename="console_hero.png")

        # Populate Box 3: Hero Image
        img_children = [
            _image_upload_block(
                file_upload_id,
                caption=_hero_image_caption(hero, topic),
            )
        ]
        inserted_img = self._replace_box_children(cstate["image_box_id"], img_children)
        gen_img_blk_id = inserted_img[0]["id"] if inserted_img else ""

        # Populate Box 4: Google Blogger (# Title + ## Subheadings + Body)
        blog_blocks: list[dict[str, Any]] = [_heading_2(bundle.blog.title)]
        blog_blocks.extend(markdown_to_notion_blocks(bundle.blog.body))
        self._replace_box_children(cstate["blog_box_id"], blog_blocks)

        # Populate Box 5: Instagram (Caption paragraphs + Hashtags line)
        ig_blocks: list[dict[str, Any]] = []
        for para in bundle.instagram.caption.split("\n\n"):
            if para.strip():
                ig_blocks.append(_paragraph(para.strip()))
        ig_blocks.append(_paragraph(" ".join(bundle.instagram.hashtags)))
        self._replace_box_children(cstate["ig_box_id"], ig_blocks)

        # Populate Box 6: Telegra.ph (Headline + <=280 char summary)
        tg_blocks: list[dict[str, Any]] = [
            _heading_3(bundle.telegraph.title),
            _paragraph(bundle.telegraph.text),
        ]
        self._replace_box_children(cstate["tg_box_id"], tg_blocks)

        state = self.notion._load_state()
        state.setdefault("my_omniposting", cstate)
        state["my_omniposting"]["generated_image_block_id"] = gen_img_blk_id
        state["my_omniposting"]["visual_prompt"] = hero.visual_prompt
        state["my_omniposting"]["active_draft_id"] = ""
        state["my_omniposting"]["active_row_ids"] = {}
        self.notion._save_state(state)

        done_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        self._update_status_banner(
            cstate["status_box_id"],
            f"✍️ [{done_str}] AI 초안 · 대표 이미지 불러오기 완료! (모델: {bundle.model_used})\n"
            f"아래 2단계 편집창에서 문장을 내 스타일로 자유롭게 수정한 뒤 "
            f"[🚀 2. 3개 블로그 실시간 배포하기] 또는 [💾 임시저장만 하기]를 클릭하세요.",
            emoji="✨",
            color="purple_background",
        )

        return {
            "topic": topic,
            "user_notes": user_notes,
            "model_used": bundle.model_used,
            "image_model_used": hero.model_used,
            "blog_title": bundle.blog.title,
            "blog_chars": bundle.blog.metrics.char_count_without_spaces,
            "instagram_chars": bundle.instagram.metrics.char_count_with_spaces,
            "telegraph_chars": len(bundle.telegraph.text),
        }

    def _archive_console_rows_to_notion_db(
        self,
        *,
        snap: dict[str, Any],
        image_bytes: bytes,
        publish_status: str,
        existing_row_ids: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Insert or update the 3 platform rows in My OmniPosting's dedicated Archive Inline DB."""
        cstate = self.ensure_console_layout()
        state = self.notion._load_state()
        database_id = cstate.get("console_database_id") or state.get("database_id", "")
        data_source_id = cstate.get("console_data_source_id") or state.get("data_source_id")

        _, notion_png, _, _ = optimize_png_bytes(image_bytes)
        file_upload_id = self.notion.upload_image_direct(notion_png, filename="hero_image.png")
        now_kst = datetime.now(KST)
        iso_ts = now_kst.isoformat(timespec="seconds")

        # If loaded from an existing saved draft, update those existing 3 rows instead of duplicating
        if existing_row_ids and all(existing_row_ids.get(k) for k in ("instagram", "blog", "telegraph")):
            for key in ("instagram", "blog", "telegraph"):
                self._update_console_row_status(
                    row_page_id=existing_row_ids[key],
                    publish_status=publish_status,
                )
            return dict(existing_row_ids)

        visual_prompt = (state.get("my_omniposting") or {}).get("visual_prompt") or "My OmniPosting Editor Console"
        ig_text = snap["instagram_text"]
        blog_title = snap["blog_title"] or snap["topic"]
        blog_body = snap["blog_body"]
        tg_title = snap["telegraph_title"] or f"{snap['topic']} — 핵심 브리핑"
        tg_text = snap["telegraph_text"]

        specs = [
            (
                "instagram",
                "인스타그램",
                f"[인스타그램 | 에디터작성] {snap['topic']}",
                ig_text,
                len(ig_text),
                f"Notion 메뉴판 작성·검수본 | 전체 {len(ig_text)}자 | 해시태그 {len(extract_hashtags(ig_text))}개",
            ),
            (
                "blog",
                "구글 블로그",
                f"[구글 블로그 | 에디터작성] {blog_title}",
                f"# {blog_title}\n\n{blog_body}",
                len("".join(blog_body.split())),
                f"Notion 메뉴판 작성·검수본 | 본문 공백제외 {len(''.join(blog_body.split()))}자",
            ),
            (
                "telegraph",
                "Telegra.ph",
                f"[Telegra.ph | 에디터작성] {tg_title}",
                f"# {tg_title}\n\n{tg_text}",
                len(tg_text),
                f"Notion 메뉴판 작성·검수본 | 핵심 브리핑 {len(tg_text)}/280자",
            ),
        ]

        row_ids: dict[str, str] = {}
        for pkey, pname, rtitle, full_md, ccount, msummary in specs:
            row_info = self.notion._insert_database_row(
                database_id=database_id,
                data_source_id=data_source_id,
                file_upload_id=file_upload_id,
                row_title=rtitle,
                platform_name=pname,
                tone_code="에디터작성",
                topic=snap["topic"],
                char_count=ccount,
                iso_timestamp=iso_ts,
                full_markdown=full_md,
                metric_summary=msummary,
                visual_prompt=visual_prompt,
            )
            row_ids[pkey] = row_info["id"]
            self._update_console_row_status(
                row_page_id=row_info["id"],
                publish_status=publish_status,
            )

        return row_ids

    def _update_console_row_status(self, *, row_page_id: str, publish_status: str, published_url: str = "") -> None:
        props: dict[str, Any] = {
            "발행상태": {"select": {"name": publish_status}},
            "발행URL": {"url": published_url or None},
        }
        try:
            self.notion._request("PATCH", f"/pages/{row_page_id}", json_body={"properties": props})
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not update console row %s status: %s", row_page_id, exc)

    def save_console_draft(self) -> dict[str, Any]:
        """Save current Notion console contents as a draft in the Archive DB + local quick-load store, then clear console."""
        cstate = self.ensure_console_layout()
        snap = self.read_console_snapshot()
        topic = snap["topic"] or snap["blog_title"]
        if not topic:
            raise ValueError("임시저장할 주제나 본문이 없습니다. 먼저 글을 작성하거나 Gemini로 불러와 주세요.")
        snap["topic"] = topic

        image_file = Path(snap["image_path"]) if snap["image_path"] else (OUTPUT_DIR / "대표이미지.png")
        image_bytes = image_file.read_bytes()

        state = self.notion._load_state()
        existing_rows = (state.get("my_omniposting") or {}).get("active_row_ids") or {}
        row_ids = self._archive_console_rows_to_notion_db(
            snap=snap,
            image_bytes=image_bytes,
            publish_status="임시저장",
            existing_row_ids=existing_rows if existing_rows else None,
        )

        draft_id = (state.get("my_omniposting") or {}).get("active_draft_id") or uuid.uuid4().hex[:10]
        draft_img_path = RUNTIME_DIR / f".notion_console_draft_{draft_id}.png"
        shutil.copyfile(image_file, draft_img_path)

        drafts = self.list_saved_drafts()
        drafts = [d for d in drafts if d.get("draft_id") != draft_id]
        saved_at = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        draft_record = {
            "draft_id": draft_id,
            "saved_at": saved_at,
            "topic": snap["topic"],
            "user_notes": snap["user_notes"],
            "blog_title": snap["blog_title"],
            "blog_body": snap["blog_body"],
            "instagram_text": snap["instagram_text"],
            "telegraph_title": snap["telegraph_title"],
            "telegraph_text": snap["telegraph_text"],
            "draft_image_path": str(draft_img_path),
            "notion_row_ids": row_ids,
        }
        drafts.insert(0, draft_record)
        CONSOLE_DRAFTS_PATH.write_text(json.dumps(drafts[:30], ensure_ascii=False, indent=2), encoding="utf-8")

        self.reset_console_inputs(
            custom_banner=(
                f"💾 [{saved_at}] '{snap['topic']}' 초안이 아래 아카이브 표에 [임시저장] 되었습니다!\n"
                f"상단 입력창은 새 글을 쓸 수 있게 비워두었습니다. 언제든 [📂 임시저장 글 불러오기]로 다시 불러와 배포할 수 있습니다."
            ),
            banner_color="yellow_background",
        )
        return draft_record

    def _read_local_drafts(self) -> list[dict[str, Any]]:
        if not CONSOLE_DRAFTS_PATH.exists():
            return []
        try:
            payload = json.loads(CONSOLE_DRAFTS_PATH.read_text(encoding="utf-8"))
            return payload if isinstance(payload, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _page_plain_markdown(self, page_id: str) -> str:
        lines: list[str] = []
        for child in self._list_block_children(page_id):
            btype = str(child.get("type") or "")
            if btype in {"callout", "image", "divider"}:
                continue
            text = self._block_plain_text(child).strip()
            if not text:
                continue
            if btype == "heading_1":
                lines.append(f"# {text}")
            elif btype in {"heading_2", "heading_3"}:
                lines.append(f"## {text}")
            elif btype == "bulleted_list_item":
                lines.append(f"- {text}")
            else:
                lines.append(text)
        return "\n\n".join(lines).strip()

    def _list_drafts_from_notion(self) -> list[dict[str, Any]]:
        """Rebuild draft cards from Notion archive rows when the local draft file is empty."""
        cstate = self.ensure_console_layout()
        ds_id = cstate.get("console_data_source_id")
        if not ds_id:
            return []
        try:
            query = self.notion._request(
                "POST",
                f"/data_sources/{ds_id}/query",
                json_body={
                    "page_size": 30,
                    "filter": {"property": "발행상태", "select": {"equals": "임시저장"}},
                    "sorts": [{"property": "생성일시", "direction": "descending"}],
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Notion draft recovery query skipped: %s", exc)
            return []

        grouped: dict[str, dict[str, Any]] = {}
        for stub in query.get("results") or []:
            props = stub.get("properties") or {}
            topic = "".join(t.get("plain_text", "") for t in (props.get("주제") or {}).get("rich_text", []))
            title = "".join(t.get("plain_text", "") for t in (props.get("제목") or {}).get("title", []))
            platform = ((props.get("플랫폼") or {}).get("select") or {}).get("name", "")
            created = ((props.get("생성일시") or {}).get("date") or {}).get("start") or ""
            group_key = f"{topic}|{created[:16]}"
            draft = grouped.setdefault(
                group_key,
                {
                    "draft_id": stub["id"].replace("-", "")[:10],
                    "saved_at": created[:16].replace("T", " "),
                    "topic": topic or title,
                    "user_notes": "",
                    "blog_title": "",
                    "blog_body": "",
                    "instagram_text": "",
                    "telegraph_title": "",
                    "telegraph_text": "",
                    "draft_image_path": "",
                    "notion_row_ids": {},
                },
            )
            body = self._page_plain_markdown(stub["id"])
            if platform == "구글 블로그":
                draft["notion_row_ids"]["blog"] = stub["id"]
                draft["draft_id"] = stub["id"].replace("-", "")[:10]
                lines = [ln for ln in body.splitlines() if ln.strip()]
                if lines and lines[0].startswith("# "):
                    draft["blog_title"] = lines[0][2:].strip()
                    draft["blog_body"] = "\n".join(lines[1:]).strip()
                else:
                    draft["blog_title"] = title.replace("[구글 블로그 | 에디터작성] ", "")
                    draft["blog_body"] = body
            elif platform == "인스타그램":
                draft["notion_row_ids"]["instagram"] = stub["id"]
                draft["instagram_text"] = body
            elif platform == "Telegra.ph":
                draft["notion_row_ids"]["telegraph"] = stub["id"]
                lines = [ln for ln in body.splitlines() if ln.strip()]
                if lines and lines[0].startswith("# "):
                    draft["telegraph_title"] = lines[0][2:].strip()
                    draft["telegraph_text"] = " ".join(lines[1:]).strip()
                else:
                    draft["telegraph_title"] = title.replace("[Telegra.ph | 에디터작성] ", "")
                    draft["telegraph_text"] = body
        drafts = list(grouped.values())
        if drafts:
            try:
                CONSOLE_DRAFTS_PATH.write_text(json.dumps(drafts[:30], ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
        return drafts

    def list_saved_drafts(self) -> list[dict[str, Any]]:
        local_drafts = self._read_local_drafts()
        if local_drafts:
            return local_drafts
        return self._list_drafts_from_notion()

    def load_draft_into_console(self, draft_id: str) -> dict[str, Any]:
        """Restore a previously saved draft back into the top Notion fixed editor console."""
        cstate = self.ensure_console_layout()
        drafts = self.list_saved_drafts()
        target = next((d for d in drafts if d.get("draft_id") == draft_id), None)
        if not target:
            raise ValueError(f"임시저장 초안({draft_id})을 찾을 수 없습니다.")

        self._replace_box_children(cstate["topic_box_id"], [_paragraph(target["topic"])])
        self._replace_box_children(
            cstate["notes_box_id"],
            [_paragraph(target["user_notes"] or NOTES_PLACEHOLDER)],
        )

        draft_img = Path(target.get("draft_image_path") or "")
        if not draft_img.exists():
            draft_img = OUTPUT_DIR / "대표이미지.png"
        if draft_img.exists():
            shutil.copyfile(draft_img, CONSOLE_HERO_PATH)
            _, notion_png, _, _ = optimize_png_bytes(CONSOLE_HERO_PATH.read_bytes())
            upload_id = self.notion.upload_image_direct(notion_png, filename="draft_hero.png")
            inserted_img = self._replace_box_children(
                cstate["image_box_id"],
                [_image_upload_block(upload_id, caption=f"불러온 임시저장 대표 이미지 · 주제: {target['topic']}")],
            )
        else:
            inserted_img = []

        blog_blocks: list[dict[str, Any]] = []
        if target.get("blog_title"):
            blog_blocks.append(_heading_2(target["blog_title"]))
        if target.get("blog_body"):
            blog_blocks.extend(markdown_to_notion_blocks(target["blog_body"]))
        if not blog_blocks:
            blog_blocks.append(_paragraph(BLOG_PLACEHOLDER))
        self._replace_box_children(cstate["blog_box_id"], blog_blocks)

        ig_blocks = [_paragraph(p.strip()) for p in (target.get("instagram_text") or "").split("\n\n") if p.strip()]
        if not ig_blocks:
            ig_blocks = [_paragraph(IG_PLACEHOLDER)]
        self._replace_box_children(cstate["ig_box_id"], ig_blocks)

        tg_blocks: list[dict[str, Any]] = []
        if target.get("telegraph_title"):
            tg_blocks.append(_heading_3(target["telegraph_title"]))
        if target.get("telegraph_text"):
            tg_blocks.append(_paragraph(target["telegraph_text"]))
        if not tg_blocks:
            tg_blocks.append(_paragraph(TG_PLACEHOLDER))
        self._replace_box_children(cstate["tg_box_id"], tg_blocks)

        state = self.notion._load_state()
        state.setdefault("my_omniposting", cstate)
        state["my_omniposting"]["active_draft_id"] = draft_id
        state["my_omniposting"]["active_row_ids"] = target.get("notion_row_ids") or {}
        state["my_omniposting"]["generated_image_block_id"] = inserted_img[0]["id"] if inserted_img else ""
        self.notion._save_state(state)

        now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        self._update_status_banner(
            cstate["status_box_id"],
            f"📂 [{now_str}] 임시저장 초안('{target['topic']}')을 상단 메뉴판으로 불러왔습니다! "
            f"내용을 다듬은 뒤 [🚀 2. 3개 블로그 실시간 배포하기]를 클릭하세요.",
            emoji="📂",
            color="purple_background",
        )
        return target

    async def publish_from_console(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Step 2 Action: Read edited contents from Notion Console -> Publish to 3 channels -> Archive -> Reset Console."""
        cstate = self.ensure_console_layout()
        snap = self.read_console_snapshot()

        topic = snap["topic"] or snap["blog_title"]
        if not topic:
            raise ValueError(
                "배포할 콘텐츠가 비어 있습니다. 먼저 주제를 입력하고 [✨ 1. Gemini 글·그림 가져오기]를 실행하거나 "
                "편집창에 원고를 작성해 주세요."
            )
        snap["topic"] = topic

        if not (snap["blog_body"] or snap["instagram_text"] or snap["telegraph_text"]):
            raise ValueError(
                "2단계 편집창(구글 블로그 · 인스타그램 · Telegra.ph)이 아직 비어 있습니다. "
                "먼저 [✨ 1. Gemini 글·그림 가져오기]를 클릭해 초안을 채워주세요!"
            )

        # Enforce Telegra.ph 280-char hard limit gracefully if user edited slightly over 280 chars
        if snap["telegraph_text"] and len(snap["telegraph_text"]) > 280:
            snap["telegraph_text"] = enforce_telegraph_hard_limit(snap["telegraph_text"], topic=topic)

        now_str = datetime.now(KST).strftime("%H:%M:%S")
        self._update_status_banner(
            cstate["status_box_id"],
            f"🚀 [{now_str}] '{topic}' 최종 원고를 인스타그램 · 구글 블로그 · Telegra.ph 3곳에 동시 발행하고 있습니다...",
            emoji="🚀",
            color="yellow_background",
        )

        image_file = Path(snap["image_path"]) if snap["image_path"] else (OUTPUT_DIR / "대표이미지.png")
        image_bytes = image_file.read_bytes()

        state = self.notion._load_state()
        existing_rows = (state.get("my_omniposting") or {}).get("active_row_ids") or {}
        active_draft_id = (state.get("my_omniposting") or {}).get("active_draft_id") or ""

        row_ids = self._archive_console_rows_to_notion_db(
            snap=snap,
            image_bytes=image_bytes,
            publish_status="미발행" if dry_run else "발행완료",
            existing_row_ids=existing_rows if existing_rows else None,
        )

        manager = PublishManager(self.settings)
        pub_requests: list[PublishRequest] = []
        if snap["instagram_text"]:
            pub_requests.append(
                PublishRequest(
                    platform="instagram",
                    text=snap["instagram_text"],
                    image_path=str(image_file),
                    dry_run=dry_run,
                    attach_image=True,
                    notion_row_id=row_ids.get("instagram"),
                )
            )
        if snap["blog_body"]:
            pub_requests.append(
                PublishRequest(
                    platform="blog",
                    title=snap["blog_title"] or topic,
                    body=snap["blog_body"],
                    image_path=str(image_file),
                    dry_run=dry_run,
                    blog_status="publish",
                    attach_image=True,
                    notion_row_id=row_ids.get("blog"),
                )
            )
        if snap["telegraph_text"]:
            pub_requests.append(
                PublishRequest(
                    platform="telegraph",
                    title=snap["telegraph_title"] or f"{topic} — 핵심 브리핑",
                    text=snap["telegraph_text"],
                    image_path=str(image_file),
                    dry_run=dry_run,
                    attach_image=True,
                    notion_row_id=row_ids.get("telegraph"),
                )
            )

        results = await manager.publish_platforms(pub_requests)
        all_ok = all(r.success for r in results)

        label_map = {"instagram": "Instagram", "blog": "Google Blogger", "telegraph": "Telegra.ph"}
        live_links = [
            (label_map.get(r.platform, r.platform), r.published_url)
            for r in results
            if r.success and r.published_url
        ]

        if all_ok and not dry_run:
            self._record_published_story(topic=topic, results=results, snap=snap)
            # Remove from pending drafts list if it came from a saved draft
            if active_draft_id:
                remaining = [d for d in self.list_saved_drafts() if d.get("draft_id") != active_draft_id]
                CONSOLE_DRAFTS_PATH.write_text(json.dumps(remaining, ensure_ascii=False, indent=2), encoding="utf-8")

            done_time = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
            self.reset_console_inputs(
                custom_banner=(
                    f"✅ [{done_time}] '{topic}' 3개 채널 실시간 공개 배포 완료 & 하단 아카이브 표 기록 완료!\n"
                    f"내일 새 글을 바로 작성하실 수 있도록 아래 입력창을 깨끗하게 초기화했습니다."
                ),
                banner_emoji="🎉",
                banner_color="green_background",
                banner_links=live_links,
            )
        elif not all_ok:
            failed_msgs = "; ".join(f"{r.platform}: {r.error or r.message}" for r in results if not r.success)
            self._update_status_banner(
                cstate["status_box_id"],
                f"⚠️ 일부 채널 발행 실패 ({failed_msgs}) — 원고 보호를 위해 입력창 내용을 그대로 유지했습니다.",
                emoji="⚠️",
                color="red_background",
                links=live_links,
            )

        return {
            "overall_success": all_ok,
            "topic": topic,
            "dry_run": dry_run,
            "notion_row_ids": row_ids,
            "results": [r.to_dict() for r in results],
        }

    def reset_console_inputs(
        self,
        *,
        custom_banner: str = "",
        banner_emoji: str = "🟢",
        banner_color: str = "blue_background",
        banner_links: list[tuple[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Clear all 6 fixed console containers back to clean ready placeholders."""
        cstate = self.ensure_console_layout()
        self._replace_box_children(cstate["topic_box_id"], [_paragraph(TOPIC_PLACEHOLDER)])
        self._replace_box_children(cstate["notes_box_id"], [_paragraph(NOTES_PLACEHOLDER)])
        self._replace_box_children(cstate["image_box_id"], [_paragraph(IMAGE_PLACEHOLDER)])
        self._replace_box_children(cstate["blog_box_id"], [_paragraph(BLOG_PLACEHOLDER)])
        self._replace_box_children(cstate["ig_box_id"], [_paragraph(IG_PLACEHOLDER)])
        self._replace_box_children(cstate["tg_box_id"], [_paragraph(TG_PLACEHOLDER)])

        state = self.notion._load_state()
        if "my_omniposting" in state:
            state["my_omniposting"]["active_draft_id"] = ""
            state["my_omniposting"]["active_row_ids"] = {}
            state["my_omniposting"]["generated_image_block_id"] = ""
            state["my_omniposting"]["visual_prompt"] = ""
            self.notion._save_state(state)

        now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        msg = custom_banner or (
            f"🟢 입력창 초기화 완료 ({now_str}) — 새로운 주제를 입력하고 [✨ 1. Gemini 글·그림 가져오기]를 클릭하세요!"
        )
        self._update_status_banner(
            cstate["status_box_id"],
            msg,
            emoji=banner_emoji,
            color=banner_color,
            links=banner_links,
        )
        return {"reset": True, "timestamp": now_str}

    # ------------------------------------------------------------------
    # Bidirectional Web Studio ('My OmniPosting' Web Desk) Operations
    # ------------------------------------------------------------------

    def get_browser_page_url(self) -> str:
        cstate = self.ensure_console_layout()
        pid = (cstate.get("console_page_id") or "").replace("-", "")
        return f"https://www.notion.so/{pid}" if pid else (cstate.get("console_page_url") or "")

    def mirror_payload_to_notion_boxes(
        self,
        *,
        topic: str,
        user_notes: str,
        blog_title: str,
        blog_body: str,
        instagram_text: str,
        telegraph_title: str,
        telegraph_text: str,
        notion_png_bytes: bytes | None = None,
        image_caption: str = "",
        visual_prompt: str = "",
        banner_message: str = "",
    ) -> None:
        """Mirror Web Desk inputs, generated/uploaded image, and 3 channel drafts into Notion 'My OmniPosting'."""
        cstate = self.ensure_console_layout()
        self._replace_box_children(cstate["topic_box_id"], [_paragraph(topic or TOPIC_PLACEHOLDER)])
        self._replace_box_children(cstate["notes_box_id"], [_paragraph(user_notes or NOTES_PLACEHOLDER)])

        gen_img_blk_id = cstate.get("generated_image_block_id", "")
        if notion_png_bytes:
            upload_id = self.notion.upload_image_direct(notion_png_bytes, filename="web_desk_hero.png")
            inserted = self._replace_box_children(
                cstate["image_box_id"],
                [_image_upload_block(upload_id, caption=image_caption or f"대표 이미지 · 주제: {topic}")],
            )
            gen_img_blk_id = inserted[0]["id"] if inserted else ""

        blog_blocks: list[dict[str, Any]] = []
        if blog_title:
            blog_blocks.append(_heading_2(blog_title))
        if blog_body:
            blog_blocks.extend(markdown_to_notion_blocks(blog_body))
        self._replace_box_children(cstate["blog_box_id"], blog_blocks or [_paragraph(BLOG_PLACEHOLDER)])

        ig_blocks = [_paragraph(p.strip()) for p in (instagram_text or "").split("\n\n") if p.strip()]
        self._replace_box_children(cstate["ig_box_id"], ig_blocks or [_paragraph(IG_PLACEHOLDER)])

        tg_blocks: list[dict[str, Any]] = []
        if telegraph_title:
            tg_blocks.append(_heading_3(telegraph_title))
        if telegraph_text:
            tg_blocks.append(_paragraph(telegraph_text))
        self._replace_box_children(cstate["tg_box_id"], tg_blocks or [_paragraph(TG_PLACEHOLDER)])

        state = self.notion._load_state()
        state.setdefault("my_omniposting", cstate)
        state["my_omniposting"]["generated_image_block_id"] = gen_img_blk_id
        if visual_prompt:
            state["my_omniposting"]["visual_prompt"] = visual_prompt
        self.notion._save_state(state)

        if banner_message:
            self._update_status_banner(
                cstate["status_box_id"],
                banner_message,
                emoji="✨",
                color="purple_background",
            )

    def generate_for_web_desk(
        self,
        *,
        topic: str,
        user_notes: str = "",
        sync_notion: bool = True,
    ) -> dict[str, Any]:
        """Generate 3-channel drafts + 16:9 image for OmniPost Web Desk and optionally mirror to Notion."""
        clean_topic = (topic or "").strip()
        clean_notes = (user_notes or "").strip()
        if not clean_topic:
            raise ValueError("오늘 다룰 주제를 먼저 입력해 주세요.")

        gemini = GeminiContentService(self.settings)
        bundle = gemini.generate_platform_bundle(topic=clean_topic, tone="default", user_notes=clean_notes)
        hero = gemini.generate_hero_image(topic=clean_topic, user_notes=clean_notes)
        CONSOLE_HERO_PATH.write_bytes(hero.png_bytes)

        synced = False
        if sync_notion:
            try:
                now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
                self.mirror_payload_to_notion_boxes(
                    topic=clean_topic,
                    user_notes=clean_notes,
                    blog_title=bundle.blog.title,
                    blog_body=bundle.blog.body,
                    instagram_text=bundle.instagram.full_text,
                    telegraph_title=bundle.telegraph.title,
                    telegraph_text=bundle.telegraph.text,
                    notion_png_bytes=hero.notion_png_bytes,
                    image_caption=_hero_image_caption(hero, clean_topic),
                    visual_prompt=hero.visual_prompt,
                    banner_message=(
                        f"✍️ [{now_str}] OmniPost 웹 화면에서 생성한 AI 초안·이미지가 동기화되었습니다! (모델: {bundle.model_used})"
                    ),
                )
                synced = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Optional Notion mirror during web generate skipped: %s", exc)

        return {
            "topic": clean_topic,
            "user_notes": clean_notes,
            "blog_title": bundle.blog.title,
            "blog_body": bundle.blog.body,
            "instagram_text": bundle.instagram.full_text,
            "telegraph_title": bundle.telegraph.title,
            "telegraph_text": bundle.telegraph.text,
            "model_used": bundle.model_used,
            "image_model_used": hero.model_used,
            "image_resolution": f"{hero.width}x{hero.height}",
            "synced_to_notion": synced,
        }

    def upload_custom_image_for_desk(
        self,
        raw_bytes: bytes,
        *,
        topic: str = "",
        sync_notion: bool = True,
    ) -> dict[str, Any]:
        """Replace active desk hero image with user's custom photo and optionally mirror into Notion Box 3."""
        high_png, notion_png, width, height = optimize_png_bytes(raw_bytes)
        CONSOLE_HERO_PATH.write_bytes(high_png)
        synced = False
        if sync_notion:
            try:
                cstate = self.ensure_console_layout()
                upload_id = self.notion.upload_image_direct(notion_png, filename="custom_hero.png")
                inserted = self._replace_box_children(
                    cstate["image_box_id"],
                    [_image_upload_block(upload_id, caption=f"사용자 직접 업로드 이미지 ({width}x{height}) · {topic}")],
                )
                state = self.notion._load_state()
                if "my_omniposting" in state and inserted:
                    state["my_omniposting"]["generated_image_block_id"] = inserted[0]["id"]
                    self.notion._save_state(state)
                synced = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Optional Notion custom image sync skipped: %s", exc)
        return {"width": width, "height": height, "synced_to_notion": synced}

    def save_draft_from_web_desk(
        self,
        snap: dict[str, Any],
        *,
        active_draft_id: str = "",
        sync_notion: bool = True,
    ) -> dict[str, Any]:
        """Save Web Desk draft into Notion 'My OmniPosting' Archive DB + local draft store."""
        topic = (snap.get("topic") or snap.get("blog_title") or "").strip()
        if not topic:
            raise ValueError("임시저장할 주제나 본문을 먼저 입력해 주세요.")
        snap = dict(snap)
        snap["topic"] = topic

        img_file = CONSOLE_HERO_PATH if CONSOLE_HERO_PATH.exists() else (OUTPUT_DIR / "대표이미지.png")
        img_bytes = img_file.read_bytes()

        existing_rows: dict[str, str] = {}
        if active_draft_id:
            prev = next((d for d in self.list_saved_drafts() if d.get("draft_id") == active_draft_id), None)
            if prev:
                existing_rows = prev.get("notion_row_ids") or {}

        row_ids: dict[str, str] = {}
        if sync_notion:
            row_ids = self._archive_console_rows_to_notion_db(
                snap=snap,
                image_bytes=img_bytes,
                publish_status="임시저장",
                existing_row_ids=existing_rows if existing_rows else None,
            )

        draft_id = active_draft_id or uuid.uuid4().hex[:10]
        draft_img_path = RUNTIME_DIR / f".notion_console_draft_{draft_id}.png"
        shutil.copyfile(img_file, draft_img_path)

        drafts = [d for d in self.list_saved_drafts() if d.get("draft_id") != draft_id]
        saved_at = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        record = {
            "draft_id": draft_id,
            "saved_at": saved_at,
            "topic": snap["topic"],
            "user_notes": snap.get("user_notes", ""),
            "blog_title": snap.get("blog_title", ""),
            "blog_body": snap.get("blog_body", ""),
            "instagram_text": snap.get("instagram_text", ""),
            "telegraph_title": snap.get("telegraph_title", ""),
            "telegraph_text": snap.get("telegraph_text", ""),
            "draft_image_path": str(draft_img_path),
            "notion_row_ids": row_ids,
        }
        drafts.insert(0, record)
        CONSOLE_DRAFTS_PATH.write_text(json.dumps(drafts[:30], ensure_ascii=False, indent=2), encoding="utf-8")

        if sync_notion:
            try:
                self.reset_console_inputs(
                    custom_banner=(
                        f"💾 [{saved_at}] OmniPost 웹 화면에서 '{topic}' 초안이 하단 아카이브 표에 [임시저장] 되었습니다!"
                    ),
                    banner_color="yellow_background",
                )
            except Exception:  # noqa: BLE001
                pass
        return record

    async def publish_from_web_desk(
        self,
        snap: dict[str, Any],
        *,
        platforms: list[str],
        dry_run: bool = False,
        blog_status: str = "publish",
        attach_image: bool = True,
        active_draft_id: str = "",
        sync_notion: bool = True,
    ) -> dict[str, Any]:
        """Publish Web Desk edited contents across selected channels, archive to Notion DB, and sync live URLs."""
        topic = (snap.get("topic") or snap.get("blog_title") or "").strip()
        if not topic:
            raise ValueError("배포할 주제 또는 블로그 제목을 입력해 주세요.")
        snap = dict(snap)
        snap["topic"] = topic

        if "telegraph" in platforms and snap.get("telegraph_text") and len(snap["telegraph_text"]) > 280:
            snap["telegraph_text"] = enforce_telegraph_hard_limit(snap["telegraph_text"], topic=topic)

        img_file = CONSOLE_HERO_PATH if CONSOLE_HERO_PATH.exists() else (OUTPUT_DIR / "대표이미지.png")
        img_bytes = img_file.read_bytes()

        existing_rows: dict[str, str] = {}
        if active_draft_id:
            prev = next((d for d in self.list_saved_drafts() if d.get("draft_id") == active_draft_id), None)
            if prev:
                existing_rows = prev.get("notion_row_ids") or {}

        row_ids: dict[str, str] = {}
        if sync_notion and not dry_run:
            row_ids = self._archive_console_rows_to_notion_db(
                snap=snap,
                image_bytes=img_bytes,
                publish_status="발행완료",
                existing_row_ids=existing_rows if existing_rows else None,
            )

        manager = PublishManager(self.settings)
        reqs: list[PublishRequest] = []
        for p in platforms:
            if p == "blog":
                reqs.append(
                    PublishRequest(
                        platform="blog",
                        title=snap.get("blog_title") or topic,
                        body=snap.get("blog_body") or "",
                        image_path=str(img_file),
                        dry_run=dry_run,
                        blog_status=blog_status,
                        attach_image=attach_image,
                        notion_row_id=row_ids.get("blog"),
                    )
                )
            elif p == "instagram":
                reqs.append(
                    PublishRequest(
                        platform="instagram",
                        text=snap.get("instagram_text") or "",
                        image_path=str(img_file),
                        dry_run=dry_run,
                        attach_image=True,
                        notion_row_id=row_ids.get("instagram"),
                    )
                )
            elif p == "telegraph":
                reqs.append(
                    PublishRequest(
                        platform="telegraph",
                        title=snap.get("telegraph_title") or f"{topic} — 핵심 브리핑",
                        text=snap.get("telegraph_text") or "",
                        image_path=str(img_file),
                        dry_run=dry_run,
                        attach_image=attach_image,
                        notion_row_id=row_ids.get("telegraph"),
                    )
                )

        results = await manager.publish_platforms(reqs)
        all_ok = all(r.success for r in results)

        label_map = {"instagram": "Instagram", "blog": "Google Blogger", "telegraph": "Telegra.ph"}
        live_links = [
            (label_map.get(r.platform, r.platform), r.published_url)
            for r in results
            if r.success and r.published_url
        ]

        if (not dry_run) and any(r.success for r in results):
            self._record_published_story(topic=topic, results=results, snap=snap)
        if all_ok and not dry_run:
            if active_draft_id:
                remaining = [d for d in self.list_saved_drafts() if d.get("draft_id") != active_draft_id]
                CONSOLE_DRAFTS_PATH.write_text(json.dumps(remaining, ensure_ascii=False, indent=2), encoding="utf-8")
            if sync_notion and len(platforms) == 3:
                try:
                    done_time = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
                    self.reset_console_inputs(
                        custom_banner=(
                            f"✅ [{done_time}] OmniPost 웹 화면에서 '{topic}' 3개 채널 공개 배포 & 하단 아카이브 누적 완료!"
                        ),
                        banner_emoji="🎉",
                        banner_color="green_background",
                        banner_links=live_links,
                    )
                except Exception:  # noqa: BLE001
                    pass

        return {
            "overall_success": all_ok,
            "topic": topic,
            "dry_run": dry_run,
            "notion_row_ids": row_ids,
            "results": [r.to_dict() for r in results],
        }

    def _read_published_stories(self) -> list[dict[str, Any]]:
        if not PUBLISHED_STORIES_PATH.exists():
            return []
        try:
            payload = json.loads(PUBLISHED_STORIES_PATH.read_text(encoding="utf-8"))
            return payload if isinstance(payload, list) else []
        except Exception:  # noqa: BLE001
            return []

    def _record_published_story(self, *, topic: str, results: list[Any], snap: dict[str, Any]) -> None:
        channels: dict[str, Any] = {}
        for item in results:
            platform = getattr(item, "platform", "") or ""
            channels[platform] = {
                "success": bool(getattr(item, "success", False)),
                "published_url": getattr(item, "published_url", "") or "",
                "message": getattr(item, "message", "") or "",
            }
        record = {
            "story_id": uuid.uuid4().hex[:10],
            "topic": topic,
            "blog_title": snap.get("blog_title") or topic,
            "published_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
            "channels": channels,
        }
        stories = [row for row in self._read_published_stories() if row.get("topic") != topic]
        stories.insert(0, record)
        try:
            PUBLISHED_STORIES_PATH.write_text(json.dumps(stories[:60], ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Published story log write skipped: %s", exc)

    def list_published_stories(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return grouped live-publish records, filling gaps from Notion archive history."""
        stored = self._read_published_stories()
        try:
            history = self.list_archive_history(limit=max(limit * 3, 18), hydrate=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Published list fell back to local records: %s", exc)
            history = []
        if not history and stored:
            return stored[:limit]
        grouped: dict[str, dict[str, Any]] = {}
        for row in history:
            if (row.get("status") or "") not in {"발행완료", "미발행"}:
                continue
            topic = (row.get("topic") or row.get("title") or "").strip()
            if not topic:
                continue
            story = grouped.setdefault(
                topic,
                {
                    "story_id": topic,
                    "topic": topic,
                    "blog_title": row.get("title") or topic,
                    "published_at": row.get("created_at") or "",
                    "channels": {},
                },
            )
            platform_key = {
                "구글 블로그": "blog",
                "인스타그램": "instagram",
                "Telegra.ph": "telegraph",
            }.get(row.get("platform") or "", "")
            if platform_key:
                story["channels"][platform_key] = {
                    "success": (row.get("status") == "발행완료") or bool(row.get("published_url")),
                    "published_url": row.get("published_url") or "",
                    "status": row.get("status") or "",
                    "title": row.get("title") or "",
                }
                if row.get("created_at"):
                    story["published_at"] = row.get("created_at")
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for story in stored + list(grouped.values()):
            key = str(story.get("topic") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(story)
            if len(merged) >= limit:
                break
        return merged

    def list_archive_history(self, limit: int = 15, hydrate: bool = True) -> list[dict[str, Any]]:
        """Query the latest accumulated rows from Notion 'My OmniPosting' Archive Inline DB."""
        cstate = self.ensure_console_layout()
        ds_id = cstate.get("console_data_source_id")
        if not ds_id:
            recovered_main = self.notion.recover_existing_archive_state()
            ds_id = recovered_main.get("data_source_id")
        if not ds_id:
            return []
        try:
            q = self.notion._request(
                "POST",
                f"/data_sources/{ds_id}/query",
                json_body={
                    "page_size": min(limit, 30),
                    "sorts": [{"property": "생성일시", "direction": "descending"}],
                },
            )
            if not (q.get("results") or []):
                recovered_main = self.notion.recover_existing_archive_state()
                fallback_ds = recovered_main.get("data_source_id")
                if fallback_ds and fallback_ds != ds_id:
                    q = self.notion._request(
                        "POST",
                        f"/data_sources/{fallback_ds}/query",
                        json_body={
                            "page_size": min(limit, 30),
                            "sorts": [{"property": "생성일시", "direction": "descending"}],
                        },
                    )
            stubs = q.get("results") or []
            items: list[dict[str, Any]] = []
            for stub in stubs[:limit]:
                rid = stub["id"]
                props = stub.get("properties") or {}
                title_missing = "제목" not in props or "title" not in (props.get("제목") or {})
                platform_missing = not ((props.get("플랫폼") or {}).get("select") or {}).get("name")
                created_missing = not ((props.get("생성일시") or {}).get("date") or {}).get("start")
                topic_missing = not "".join(
                    t.get("plain_text", "") for t in ((props.get("주제") or {}).get("rich_text") or [])
                )
                if hydrate and (title_missing or platform_missing or created_missing or topic_missing):
                    full_pg = self.notion._request("GET", f"/pages/{rid}")
                    props = full_pg.get("properties") or {}
                title_txt = "".join(t.get("plain_text", "") for t in (props.get("제목") or {}).get("title", []))
                topic_txt = "".join(t.get("plain_text", "") for t in (props.get("주제") or {}).get("rich_text", []))
                platform_name = ((props.get("플랫폼") or {}).get("select") or {}).get("name", "")
                status_name = ((props.get("발행상태") or {}).get("select") or {}).get("name", "미발행")
                pub_url = (props.get("발행URL") or {}).get("url") or ""
                chars = (props.get("글자수") or {}).get("number") or 0
                created_date = ((props.get("생성일시") or {}).get("date") or {}).get("start") or ""
                items.append(
                    {
                        "id": rid,
                        "title": title_txt,
                        "topic": topic_txt,
                        "platform": platform_name,
                        "status": status_name,
                        "published_url": pub_url,
                        "char_count": chars,
                        "created_at": created_date[:16].replace("T", " "),
                    }
                )
            return items
        except Exception as exc:  # noqa: BLE001
            logger.warning("History query skipped: %s", exc)
            return []
