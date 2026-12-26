"""End-to-end orchestration pipeline connecting Gemini generation, Notion sync, local export, and optional 3-channel auto-publishing."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src.config import DEFAULT_TOPIC, OUTPUT_DIR, Settings, load_settings
from src.exporter import build_ab_conclusion_points, export_deliverables
from src.gemini_service import GeminiContentService, GeneratedImageResult, PlatformBundle
from src.notion_service import NotionService
from src.publishers import PublishManager, PublishRequest, PublishResult

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str], None]


@dataclass
class PipelineExecutionResult:
    """Complete execution result returned to CLI or FastAPI web UI."""

    topic: str
    enable_ab_test: bool
    auto_publish: bool
    elapsed_seconds: float
    default_bundle: PlatformBundle
    ab_bundles: tuple[PlatformBundle, PlatformBundle] | None
    image_result: GeneratedImageResult
    notion_result: dict[str, Any]
    saved_files: dict[str, str]
    publish_results: list[PublishResult] = field(default_factory=list)

    def to_api_dict(self) -> dict[str, Any]:
        """Serialize execution result into a JSON-friendly dictionary for the Web UI."""
        payload: dict[str, Any] = {
            "topic": self.topic,
            "enable_ab_test": self.enable_ab_test,
            "auto_publish": self.auto_publish,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "models": {
                "text_model": self.default_bundle.model_used,
                "image_model": self.image_result.model_used,
            },
            "visual_prompt": self.image_result.visual_prompt,
            "image_resolution": f"{self.image_result.width}x{self.image_result.height}",
            "default_content": _serialize_bundle(self.default_bundle),
            "ab_content": None,
            "notion": {
                "page_url": self.notion_result.get("page_url", ""),
                "rows_created_count": self.notion_result.get("rows_created_count", 0),
                "notion_version_used": self.notion_result.get("notion_version_used", ""),
                "file_upload_id": self.notion_result.get("file_upload_id", ""),
                "default_row_ids": self.notion_result.get("default_row_ids", {}),
            },
            "saved_files": self.saved_files,
            "publish_results": [r.to_dict() for r in self.publish_results],
        }
        if self.ab_bundles is not None:
            bundle_a, bundle_b = self.ab_bundles
            payload["ab_content"] = {
                "friendly_a": _serialize_bundle(bundle_a),
                "professional_b": _serialize_bundle(bundle_b),
                "conclusions": build_ab_conclusion_points(self.topic),
            }
        return payload


def _serialize_bundle(bundle: PlatformBundle) -> dict[str, Any]:
    return {
        "tone_code": bundle.tone_code,
        "tone_label": bundle.tone_label,
        "instagram": {
            "caption": bundle.instagram.caption,
            "hashtags": bundle.instagram.hashtags,
            "full_text": bundle.instagram.full_text,
            "metrics": bundle.instagram.metrics.to_dict(),
        },
        "blog": {
            "title": bundle.blog.title,
            "body": bundle.blog.body,
            "full_text": bundle.blog.full_text,
            "metrics": bundle.blog.metrics.to_dict(),
        },
        "telegraph": {
            "title": bundle.telegraph.title,
            "text": bundle.telegraph.text,
            "metrics": bundle.telegraph.metrics.to_dict(),
        },
    }


class ContentAutomationPipeline:
    """Main pipeline coordinating 3-channel text, A/B test, hero image, Notion storage, and optional auto-publishing."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()
        missing = self.settings.validate_credentials()
        if missing:
            raise ValueError(f"Missing required .env credentials: {', '.join(missing)}")
        self.gemini = GeminiContentService(self.settings)
        self.notion = NotionService(self.settings)

    def run(
        self,
        topic: str = DEFAULT_TOPIC,
        enable_ab_test: bool = True,
        auto_publish: bool = False,
        on_progress: ProgressCallback | None = None,
    ) -> PipelineExecutionResult:
        clean_topic = (topic or DEFAULT_TOPIC).strip()
        total_steps = 4 + (1 if enable_ab_test else 0) + (1 if auto_publish else 0)
        current_step = 0
        started_at = time.perf_counter()

        def notify(msg: str) -> None:
            logger.info("[%d/%d] %s", current_step, total_steps, msg)
            if on_progress:
                on_progress(current_step, total_steps, msg)

        # Step 1: Default v3 3-channel content
        current_step += 1
        notify(f"기본(v3) 3대 채널(Instagram · Google Blogger · Telegra.ph) 원고 생성 및 제약 검증 중... (주제: {clean_topic})")
        default_bundle = self.gemini.generate_platform_bundle(topic=clean_topic, tone="default")

        # Step 2 (optional): Parallel A/B test generation
        ab_bundles: tuple[PlatformBundle, PlatformBundle] | None = None
        all_bundles: list[PlatformBundle] = [default_bundle]
        if enable_ab_test:
            current_step += 1
            notify("A/B 테스트 병렬 생성 중 (Version A: 친근한 톤 vs Version B: 전문적인 톤)...")
            bundle_a, bundle_b = self.gemini.generate_ab_bundles_parallel(topic=clean_topic)
            ab_bundles = (bundle_a, bundle_b)
            all_bundles.extend([bundle_a, bundle_b])

        # Step 3: Hero image generation
        current_step += 1
        notify("영문 비주얼 프롬프트 설계 및 16:9 대표 이미지 생성·최적화 중...")
        image_result = self.gemini.generate_hero_image(topic=clean_topic)

        # Step 4: Notion Direct File Upload + Inline DB Sync
        current_step += 1
        notify(f"Notion 대표 이미지 직접 업로드 및 인라인 DB ({len(all_bundles) * 3}개 행) 자동 적재 중...")
        ab_summary = build_ab_conclusion_points(clean_topic) if enable_ab_test else []
        notion_result = self.notion.sync_pipeline_results(
            topic=clean_topic,
            bundles=all_bundles,
            hero_png_bytes=image_result.notion_png_bytes,
            visual_prompt=image_result.visual_prompt,
            ab_summary_lines=ab_summary,
        )

        # Step 5: Export local deliverables (ensures 결과물/대표이미지.png is written before live publishing)
        current_step += 1
        notify("제출용 로컬 산출물(결과물/*.md, 대표이미지.png, 워크플로우내보내기.json) 패키징 중...")
        saved_files = export_deliverables(
            settings=self.settings,
            default_bundle=default_bundle,
            image_result=image_result,
            ab_bundles=ab_bundles,
            notion_result=notion_result,
        )

        # Step 6 (optional): Automatic Live Multi-Channel Publishing + Notion 발행URL Sync
        publish_results: list[PublishResult] = []
        if auto_publish:
            current_step += 1
            notify("연결된 퍼블릭 채널(Instagram · Google Blogger · Telegra.ph) 실시간 병렬 발행 및 Notion 발행URL 동기화 중...")
            manager = PublishManager(self.settings, notion_service=self.notion)
            status_map = manager.get_status_summary()["platforms"]
            row_ids = notion_result.get("default_row_ids") or {}
            hero_path = str(OUTPUT_DIR / "대표이미지.png")

            auto_requests: list[PublishRequest] = []
            if status_map["instagram"]["configured"]:
                auto_requests.append(
                    PublishRequest(
                        platform="instagram",
                        text=default_bundle.instagram.full_text,
                        image_path=hero_path,
                        dry_run=False,
                        attach_image=True,
                        notion_row_id=row_ids.get("instagram"),
                    )
                )
            if status_map["blog"]["configured"]:
                auto_requests.append(
                    PublishRequest(
                        platform="blog",
                        title=default_bundle.blog.title,
                        body=default_bundle.blog.body,
                        image_path=hero_path,
                        dry_run=False,
                        blog_status="publish",
                        attach_image=True,
                        notion_row_id=row_ids.get("blog"),
                    )
                )
            if status_map["telegraph"]["configured"]:
                auto_requests.append(
                    PublishRequest(
                        platform="telegraph",
                        title=default_bundle.telegraph.title,
                        text=default_bundle.telegraph.text,
                        image_path=hero_path,
                        dry_run=False,
                        attach_image=True,
                        notion_row_id=row_ids.get("telegraph"),
                    )
                )

            if auto_requests:
                publish_results = manager.publish_platforms_sync(auto_requests)

        elapsed = time.perf_counter() - started_at
        pub_ok_count = sum(1 for r in publish_results if r.success)
        extra_msg = f", 실시간 공개 발행 {pub_ok_count}개 채널 완료" if auto_publish else ""
        notify(f"전체 파이프라인 완료! ({elapsed:.1f}초 소요, Notion {notion_result['rows_created_count']}행 저장{extra_msg})")
        log_path = OUTPUT_DIR / "실행로그.md"
        log_lines = [
            "# OmniPost 실행 로그",
            "",
            f"- 주제 입력: {clean_topic}",
            f"- A/B 테스트: {'사용' if enable_ab_test else '미사용'}",
            f"- 자동 발행: {'사용' if auto_publish else '미사용'}",
            f"- 소요 시간: {elapsed:.1f}초",
            f"- 텍스트 모델: {default_bundle.model_used}",
            f"- 이미지 모델: {image_result.model_used}",
            f"- 대표 이미지: {image_result.width}x{image_result.height}",
            f"- Notion 저장 행: {notion_result.get('rows_created_count', 0)}",
            f"- Notion 페이지: {notion_result.get('page_url', '')}",
            "",
            "## 단계",
            "",
            "1. 주제 입력 후 인스타그램·구글 블로그·X(구 트위터) 원고 생성",
            "2. A/B 톤 비교 생성" if enable_ab_test else "2. A/B 테스트 생략",
            "3. 주제 맞춤 대표 이미지 생성",
            "4. Notion 협업 페이지에 텍스트와 이미지 저장",
            "5. 결과물 폴더에 플랫폼별 파일 저장",
            "",
            "## 산출 파일",
            "",
        ]
        for key, path in saved_files.items():
            try:
                shown = str(Path(path).resolve().relative_to(OUTPUT_DIR.parent.resolve()))
            except ValueError:
                shown = Path(path).name
            log_lines.append(f"- {key}: `{shown.replace(chr(92), '/')}`")
        log_path.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        saved_files["run_log"] = str(log_path)

        return PipelineExecutionResult(
            topic=clean_topic,
            enable_ab_test=enable_ab_test,
            auto_publish=auto_publish,
            elapsed_seconds=elapsed,
            default_bundle=default_bundle,
            ab_bundles=ab_bundles,
            image_result=image_result,
            notion_result=notion_result,
            saved_files=saved_files,
            publish_results=publish_results,
        )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    pipeline = ContentAutomationPipeline()
    result = pipeline.run(topic=DEFAULT_TOPIC, enable_ab_test=True, auto_publish=False)
    print(f"Completed in {result.elapsed_seconds:.2f}s | Notion rows: {result.notion_result['rows_created_count']}")
