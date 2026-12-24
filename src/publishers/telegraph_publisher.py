"""Telegra.ph permanent instant-article publisher (<=280-char core briefing + top 16:9 hero image)."""

from __future__ import annotations

import json
import time
from typing import Any

import requests

from src.config import Settings, upsert_env_variables
from src.publishers.base import BasePublisher, PublishRequest, PublishResult
from src.publishers.image_host import PublicImageHost

TELEGRAPH_API_BASE = "https://api.telegra.ph"


class TelegraphPublisher(BasePublisher):
    """Publish <=280-character core briefing card with 16:9 hero image to a permanent Telegra.ph public URL."""

    platform_name = "telegraph"
    provider_name = "telegraph_api"

    def __init__(
        self,
        settings: Settings,
        *,
        image_host: PublicImageHost | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.image_host = image_host or PublicImageHost(settings, session=self.session)
        self._runtime_token = settings.telegraph_access_token

    def check_credentials(self) -> tuple[bool, list[str]]:
        if self._runtime_token:
            return True, []
        return False, ["TELEGRAPH_ACCESS_TOKEN"]

    @staticmethod
    def validate_briefing_text(text: str) -> str:
        """Strictly enforce 1 <= len(text) <= 280 for the Telegra.ph micro-briefing channel."""
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("Telegra.ph briefing text cannot be empty.")
        if len(cleaned) > 280:
            raise ValueError(
                f"Telegra.ph 핵심 브리핑 글자 수가 280자 제한을 초과했습니다 (현재 {len(cleaned)}자)."
            )
        return cleaned

    def _ensure_access_token(self) -> str:
        if self._runtime_token:
            return self._runtime_token
        resp = self.session.post(
            f"{TELEGRAPH_API_BASE}/createAccount",
            data={
                "short_name": "OmniPost",
                "author_name": self.settings.telegraph_author_name or "OmniPost AI Hub",
            },
            timeout=20,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Telegra.ph createAccount HTTP {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegra.ph createAccount failed: {payload}")
        token = str((payload.get("result") or {}).get("access_token") or "").strip()
        if not token:
            raise RuntimeError("Telegra.ph createAccount did not return access_token.")
        self._runtime_token = token
        upsert_env_variables({"TELEGRAPH_ACCESS_TOKEN": token})
        return token

    def publish(self, request: PublishRequest) -> PublishResult:
        started = time.perf_counter()
        configured, missing = self.check_credentials()
        diagnostics: dict[str, Any] = {
            "credentials_configured": configured,
            "missing_keys": missing,
            "attach_image": request.attach_image,
        }

        try:
            clean_text = self.validate_briefing_text(request.text)
            page_title = (request.title or "").strip() or self._derive_title_from_briefing(clean_text)
            diagnostics["char_count"] = len(clean_text)
            diagnostics["title"] = page_title

            hero_url = ""
            if request.attach_image and request.image_path:
                host_ok, _ = self.image_host.check_credentials()
                if request.dry_run or host_ok:
                    hero_url, img_diag = self.image_host.upload_public_jpeg(
                        request.image_path,
                        dry_run=request.dry_run,
                        validate_ig_ratio=False,
                    )
                    diagnostics["hero_image_url"] = hero_url
                    diagnostics["media_jpeg_bytes"] = img_diag.get("jpeg_size_bytes", 0)

            nodes: list[dict[str, Any]] = []
            if hero_url:
                nodes.append(
                    {
                        "tag": "figure",
                        "children": [
                            {"tag": "img", "attrs": {"src": hero_url}},
                            {"tag": "figcaption", "children": [f"{page_title} · OmniPost AI Brief"]},
                        ],
                    }
                )
            nodes.append({"tag": "h4", "children": ["⚡ 핵심 인사이트 요약 브리핑"]})
            for line in [ln.strip() for ln in clean_text.splitlines() if ln.strip()]:
                nodes.append({"tag": "p", "children": [line]})

            if request.dry_run:
                elapsed = int((time.perf_counter() - started) * 1000)
                cred_note = "인증 토큰 준비 완료" if configured else "첫 실행 시 토큰 자동 발급"
                return PublishResult(
                    platform=self.platform_name,
                    provider=self.provider_name,
                    success=True,
                    dry_run=True,
                    published_url="https://telegra.ph/OmniPost-DryRun-Preview-12-24",
                    post_id="dryrun_telegraph_001",
                    message=f"[Dry-Run 검증 통과] {len(clean_text)}/280자 · 이미지 포함={bool(hero_url)} · {cred_note}",
                    elapsed_ms=elapsed,
                    diagnostics=diagnostics,
                )

            token = self._ensure_access_token()
            resp = self.session.post(
                f"{TELEGRAPH_API_BASE}/createPage",
                data={
                    "access_token": token,
                    "title": page_title[:200],
                    "author_name": self.settings.telegraph_author_name or "OmniPost AI Hub",
                    "content": json.dumps(nodes, ensure_ascii=False),
                    "return_content": "false",
                },
                timeout=25,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Telegra.ph createPage HTTP {resp.status_code}: {resp.text[:220]}")
            payload = resp.json()
            if not payload.get("ok"):
                raise RuntimeError(f"Telegra.ph createPage error: {payload}")

            result_obj = payload.get("result") or {}
            page_path = str(result_obj.get("path") or "")
            page_url = str(result_obj.get("url") or f"https://telegra.ph/{page_path}")

            elapsed = int((time.perf_counter() - started) * 1000)
            return PublishResult(
                platform=self.platform_name,
                provider=self.provider_name,
                success=True,
                dry_run=False,
                published_url=page_url,
                post_id=page_path,
                message=f"Telegra.ph 영구 공개 아티클 발행 완료 ({len(clean_text)}자)",
                elapsed_ms=elapsed,
                diagnostics=diagnostics,
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = int((time.perf_counter() - started) * 1000)
            return PublishResult(
                platform=self.platform_name,
                provider=self.provider_name,
                success=False,
                dry_run=request.dry_run,
                error=str(exc),
                message="Telegra.ph 발행 실패",
                elapsed_ms=elapsed,
                diagnostics=diagnostics,
            )

    @staticmethod
    def _derive_title_from_briefing(text: str) -> str:
        first_line = text.splitlines()[0].strip()
        without_tags = " ".join(tok for tok in first_line.split() if not tok.startswith("#")).strip()
        sentence = without_tags.split(".")[0].strip()
        return (sentence[:56] + "…") if len(sentence) > 56 else (sentence or "OmniPost AI Daily Briefing")
