"""Async multi-platform publishing manager for Instagram, Google Blogger, and Telegra.ph with Notion URL sync."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from src.config import Settings, load_settings
from src.notion_service import NotionService
from src.publishers.base import BasePublisher, PublishRequest, PublishResult
from src.publishers.blog_publisher import BlogPublisher
from src.publishers.image_host import PublicImageHost
from src.publishers.instagram_publisher import InstagramPublisher
from src.publishers.telegraph_publisher import TelegraphPublisher

logger = logging.getLogger(__name__)


class PublishManager:
    """Orchestrate status inspection, parallel 3-channel publishing, and Notion row URL callbacks."""

    def __init__(
        self,
        settings: Settings | None = None,
        notion_service: NotionService | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self.image_host = PublicImageHost(self.settings)
        self.publishers: dict[str, BasePublisher] = {
            "instagram": InstagramPublisher(self.settings, image_host=self.image_host),
            "blog": BlogPublisher(self.settings, image_host=self.image_host),
            "telegraph": TelegraphPublisher(self.settings, image_host=self.image_host),
        }
        self._notion = notion_service

    def _get_notion_service(self) -> NotionService | None:
        if self._notion is not None:
            return self._notion
        if self.settings.notion_api_key and self.settings.notion_page_id:
            self._notion = NotionService(self.settings)
            return self._notion
        return None

    def get_status_summary(self) -> dict[str, Any]:
        """Return masked readiness status for Instagram, Google Blogger, Telegra.ph, and Image Host."""
        ig_ok, ig_missing = self.publishers["instagram"].check_credentials()
        blog_ok, blog_missing = self.publishers["blog"].check_credentials()
        tg_ok, tg_missing = self.publishers["telegraph"].check_credentials()
        host_ok, host_missing = self.image_host.check_credentials()

        return {
            "dry_run_default": self.settings.publish_dry_run,
            "blog_default_status": self.settings.blogger_default_status,
            "blogger_oauth_ready_to_authorize": bool(
                self.settings.blogger_client_id
                and self.settings.blogger_client_secret
                and not self.settings.blogger_refresh_token
            ),
            "platforms": {
                "instagram": {
                    "configured": ig_ok,
                    "provider": self.publishers["instagram"].provider_name,
                    "image_host_provider": self.image_host.provider,
                    "missing_keys": ig_missing,
                },
                "blog": {
                    "configured": blog_ok,
                    "provider": self.publishers["blog"].provider_name,
                    "blog_id": self.settings.blogger_blog_id,
                    "missing_keys": blog_missing,
                },
                "telegraph": {
                    "configured": tg_ok,
                    "provider": self.publishers["telegraph"].provider_name,
                    "author_name": self.settings.telegraph_author_name,
                    "missing_keys": tg_missing,
                },
            },
            "image_host": {
                "configured": host_ok,
                "provider": self.image_host.provider,
                "missing_keys": host_missing,
            },
        }

    async def publish_platforms(self, requests_list: list[PublishRequest]) -> list[PublishResult]:
        """Execute selected platform publications concurrently via asyncio worker threads."""
        tasks = [asyncio.to_thread(self._publish_single_with_notion_sync, req) for req in requests_list]
        return list(await asyncio.gather(*tasks))

    def publish_platforms_sync(self, requests_list: list[PublishRequest]) -> list[PublishResult]:
        """Synchronous convenience wrapper used when auto_publish=True runs inside the pipeline worker thread."""
        return asyncio.run(self.publish_platforms(requests_list))

    def _publish_single_with_notion_sync(self, req: PublishRequest) -> PublishResult:
        publisher = self.publishers.get(req.platform)
        if publisher is None:
            return PublishResult(
                platform=req.platform,
                provider="unknown",
                success=False,
                dry_run=req.dry_run,
                error=f"Unsupported platform: {req.platform}",
                message="지원하지 않는 플랫폼입니다.",
            )

        result = publisher.publish(req)

        # Synchronize live publish outcome back to Notion inline DB row if row_id is available
        if not req.dry_run and req.notion_row_id:
            notion = self._get_notion_service()
            if notion is not None:
                status_label = "발행완료" if result.success else "실패"
                synced = notion.update_row_publish_status(
                    row_page_id=req.notion_row_id,
                    publish_status=status_label,
                    published_url=result.published_url if result.success else "",
                )
                result.notion_synced = synced

        return result
