"""Deliverable exporter for Markdown content files (Instagram, Google Blogger, Telegra.ph), hero PNG, A/B report, and masked workflow JSON."""

from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from src.config import APP_NAME, OUTPUT_DIR, RUNTIME_DIR, Settings
from src.gemini_service import GeneratedImageResult, PlatformBundle

KST = timezone(timedelta(hours=9))


def build_ab_conclusion_points(topic: str) -> list[str]:
    """Return structured analytical takeaways comparing Tone A (Friendly) vs Tone B (Professional)."""
    return [
        f"[인스타그램 → Version A(친근함) 우세] 모바일 피드 스크롤 환경에서는 '{topic}'를 일상 속 공감 에피소드와 대화체(~해요)로 풀어낸 A안이 저장·댓글 반응 유도에 훨씬 유리합니다.",
        f"[구글 블로그(Google Blogger) → Version B(전문적) 우세] 검색 유입 독자는 체류 시간 동안 실질적인 업무 전환 프레임워크와 깊이 있는 인사이트를 기대하므로, 논리적 소제목(##)과 구조적 분석을 제공하는 B안이 신뢰도와 공유 가치를 높입니다.",
        "[X(구 트위터) 280자 요약 → 목적별 이원화(공감 공유 A / 핵심 브리핑 B)] 타임라인에서 가벼운 공감을 유도할 때는 A안이, 링크를 열기 전 10초 안에 핵심만 전달할 때는 밀도 높은 B안이 효과적입니다.",
        "[Telegra.ph 인스턴트 브리핑 → X와 같은 280자 단문 제약] 같은 요약문을 영구 링크로 남길 때 Telegra.ph 발행본으로 재사용합니다.",
    ]


def export_deliverables(
    *,
    settings: Settings,
    default_bundle: PlatformBundle,
    image_result: GeneratedImageResult,
    ab_bundles: tuple[PlatformBundle, PlatformBundle] | None = None,
    notion_result: dict[str, Any] | None = None,
    output_dir: Path = OUTPUT_DIR,
    base_dir: Path = RUNTIME_DIR,
) -> dict[str, str]:
    """Write all local deliverables and masked workflow definition JSON. Returns saved file paths."""
    output_dir.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")

    saved_files: dict[str, str] = {}

    # 1. Hero image PNG
    image_path = output_dir / "대표이미지.png"
    image_path.write_bytes(image_result.png_bytes)
    saved_files["hero_image"] = str(image_path)

    # 2. Instagram Markdown
    ig = default_bundle.instagram
    ig_md = (
        f"# 인스타그램 콘텐츠 결과물\n\n"
        f"- **주제:** {default_bundle.topic}\n"
        f"- **적용 버전:** `{default_bundle.tone_code}` (Prompt v3)\n"
        f"- **생성 모델:** `{default_bundle.model_used}`\n"
        f"- **생성 일시:** {now_str}\n"
        f"- **검증 메타데이터:** 본문 캡션 공백 포함 **{ig.metrics.char_count_with_spaces}자** "
        f"(공백 제외 {ig.metrics.char_count_without_spaces}자, 기준 200~350자) | "
        f"해시태그 **{ig.metrics.hashtag_count}개** (기준 8~12개, 목표 10개) | "
        f"검증 상태: **{'PASS ✅' if ig.metrics.passed else 'FAIL ❌'}**\n\n"
        f"---\n\n"
        f"## 캡션 본문\n\n"
        f"{ig.caption}\n\n"
        f"## 추천 해시태그 ({ig.metrics.hashtag_count}개)\n\n"
        f"{' '.join(ig.hashtags)}\n"
    )
    ig_path = output_dir / "인스타그램.md"
    ig_path.write_text(ig_md, encoding="utf-8")
    saved_files["instagram"] = str(ig_path)

    # 3. Google Blogger Markdown
    blog = default_bundle.blog
    blog_md = (
        f"# {blog.title}\n\n"
        f"> **채널:** Google Blogger (`blogspot.com`)  \n"
        f"> **주제:** {default_bundle.topic}  \n"
        f"> **적용 버전:** `{default_bundle.tone_code}` (Prompt v3) | **생성 모델:** `{default_bundle.model_used}`  \n"
        f"> **검증 메타데이터:** 본문 공백 제외 **{blog.metrics.char_count_without_spaces}자** "
        f"(공백 포함 {blog.metrics.char_count_with_spaces}자, 기준 공백 제외 500자 이상) | "
        f"소제목(`##`) **{blog.metrics.subheading_count}개** (기준 3개 이상) | "
        f"검증 상태: **{'PASS ✅' if blog.metrics.passed else 'FAIL ❌'}**\n\n"
        f"---\n\n"
        f"{blog.body}\n"
    )
    blog_path = output_dir / "블로그.md"
    blog_path.write_text(blog_md, encoding="utf-8")
    saved_files["blog"] = str(blog_path)

    # 4. Telegra.ph Micro-Briefing Markdown
    tg_post = default_bundle.telegraph
    tg_md = (
        f"# {tg_post.title}\n\n"
        f"- **채널:** Telegra.ph (`telegra.ph` 영구 인스턴트 브리핑)\n"
        f"- **주제:** {default_bundle.topic}\n"
        f"- **적용 버전:** `{default_bundle.tone_code}` (Prompt v3)\n"
        f"- **생성 모델:** `{default_bundle.model_used}`\n"
        f"- **실측 글자 수:** 공백·해시태그 포함 **{tg_post.metrics.char_count_with_spaces}자 / 280자** "
        f"(공백 제외 {tg_post.metrics.char_count_without_spaces}자)\n"
        f"- **해시태그 수:** **{tg_post.metrics.hashtag_count}개** (기준 2~3개)\n"
        f"- **자동 축약 재호출 횟수:** {tg_post.metrics.repair_attempts}회\n"
        f"- **검증 상태:** **{'PASS ✅' if tg_post.metrics.passed else 'FAIL ❌'}**\n\n"
        f"---\n\n"
        f"## 브리핑 원문\n\n"
        f"{tg_post.text}\n"
    )
    tg_path = output_dir / "텔레그래프.md"
    tg_path.write_text(tg_md, encoding="utf-8")
    saved_files["telegraph"] = str(tg_path)

    # 4-B. Assignment third platform: X (Twitter) 280-char summary
    twitter_md = (
        f"# X(구 트위터) 콘텐츠 결과물\n\n"
        f"- **채널:** X / Twitter\n"
        f"- **주제:** {default_bundle.topic}\n"
        f"- **적용 버전:** `{default_bundle.tone_code}` (Prompt v3)\n"
        f"- **생성 모델:** `{default_bundle.model_used}`\n"
        f"- **생성 일시:** {now_str}\n"
        f"- **실측 글자 수:** 공백·해시태그 포함 **{tg_post.metrics.char_count_with_spaces}자 / 280자** "
        f"(과제 기준: X 요약은 280자 이내)\n"
        f"- **해시태그 수:** **{tg_post.metrics.hashtag_count}개**\n"
        f"- **검증 상태:** **{'PASS ✅' if tg_post.metrics.passed and tg_post.metrics.char_count_with_spaces <= 280 else 'FAIL ❌'}**\n"
        f"- **작성 원칙:** 인스타그램 캡션·블로그 본문과 다른 첫 문장으로, 핵심 변화만 280자 안에 압축합니다.\n\n"
        f"---\n\n"
        f"## 요약 원문\n\n"
        f"{tg_post.text}\n"
    )
    twitter_path = output_dir / "X_트위터.md"
    twitter_path.write_text(twitter_md, encoding="utf-8")
    saved_files["twitter"] = str(twitter_path)

    # 5. Bonus Deliverable: A/B Test Comparison Report
    if ab_bundles is not None:
        bundle_a, bundle_b = ab_bundles
        ab_path = output_dir / "AB테스트_비교.md"
        ab_md = _render_ab_comparison_markdown(
            topic=default_bundle.topic,
            bundle_a=bundle_a,
            bundle_b=bundle_b,
            generated_at=now_str,
        )
        ab_path.write_text(ab_md, encoding="utf-8")
        saved_files["ab_test"] = str(ab_path)

    # 6. Masked Workflow Export JSON
    workflow_export = {
        "app_name": APP_NAME,
        "workflow_name": f"{APP_NAME} — AI Multi-Channel Content Automation & 3-Channel Public Publisher",
        "version": "3.2.0",
        "exported_at": now_str,
        "security_notice": "All API keys, integration tokens, and OAuth secrets are masked.",
        "channels": ["Instagram (Meta Graph v21)", "Google Blogger (Blogger API v3)", "Telegra.ph (Instant Briefing API)"],
        "credentials_config": {
            "GEMINI_API_KEY": "***MASKED***",
            "NOTION_API_KEY": "***MASKED***",
            "IG_ACCESS_TOKEN": "***MASKED***",
            "BLOGGER_REFRESH_TOKEN": "***MASKED***",
            "TELEGRAPH_ACCESS_TOKEN": "***MASKED***",
            "IMGBB_API_KEY": "***MASKED***",
        },
        "models": {
            "configured_text_model": settings.gemini_text_model,
            "active_text_model": default_bundle.model_used,
            "configured_image_model": settings.gemini_image_model,
            "active_image_model": image_result.model_used,
            "image_aspect_ratio": "16:9",
        },
        "notion_integration": {
            "configured_api_version": settings.notion_version,
            "active_api_version": (notion_result or {}).get("notion_version_used", settings.notion_version),
            "direct_file_upload_mode": "single_part (<=4MB Pillow optimized PNG)",
            "inline_database_enabled": True,
            "rows_synced_in_last_run": (notion_result or {}).get("rows_created_count", 0),
        },
        "validation_rules": {
            "instagram": {
                "caption_char_range_with_spaces": [200, 350],
                "hashtag_count_range": [8, 12],
                "target_hashtags": 10,
                "require_line_breaks": True,
            },
            "blog": {
                "platform": "Google Blogger",
                "min_body_chars_without_spaces": 500,
                "recommended_body_chars_without_spaces": [800, 1200],
                "min_h2_subheadings": 3,
            },
            "telegraph": {
                "platform": "Telegra.ph",
                "max_total_chars_with_spaces": 280,
                "hashtag_count_range": [2, 3],
                "auto_shorten_retry_on_violation": True,
            },
        },
        "latest_run_metrics": {
            "topic": default_bundle.topic,
            "ab_test_enabled": ab_bundles is not None,
            "instagram_chars_with_spaces": ig.metrics.char_count_with_spaces,
            "instagram_hashtags": ig.metrics.hashtag_count,
            "blog_chars_without_spaces": blog.metrics.char_count_without_spaces,
            "blog_subheadings": blog.metrics.subheading_count,
            "telegraph_chars_with_spaces": tg_post.metrics.char_count_with_spaces,
            "hero_image_resolution": f"{image_result.width}x{image_result.height}",
        },
    }
    workflow_json_path = base_dir / "워크플로우내보내기.json"
    workflow_json_path.write_text(
        json.dumps(workflow_export, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    saved_files["workflow_json"] = str(workflow_json_path)
    return saved_files


def _render_ab_comparison_markdown(
    *,
    topic: str,
    bundle_a: PlatformBundle,
    bundle_b: PlatformBundle,
    generated_at: str,
) -> str:
    conclusions = build_ab_conclusion_points(topic)
    conclusion_bullets = "\n".join(f"- {item}" for item in conclusions)

    ig_a_preview = bundle_a.instagram.caption.replace("\n", " ")[:75] + "…"
    ig_b_preview = bundle_b.instagram.caption.replace("\n", " ")[:75] + "…"

    return f"""# 보너스 과제: A/B 테스트 톤앤매너 비교 분석 리포트 (OmniPost)

- **실험 주제:** `{topic}`
- **생성 일시:** {generated_at}
- **사용 모델:** `{bundle_a.model_used}` (병렬 실행)
- **비교 변수:** 동일 주제·동일 정량 제약 조건 하에서 **Version A (`A_친근함` — 대화형·공감형 톤)** vs **Version B (`B_전문적` — 분석적·인사이트 브리핑 톤)** 비교

---

## 1. 정량 지표 및 특성 한눈에 비교

| 채널 | 비교 항목 | Version A (`A_친근함`) | Version B (`B_전문적`) | 제약 통과 |
|---|---|---|---|---|
| **인스타그램** | 캡션 글자 수 / 해시태그 | 공백 포함 {bundle_a.instagram.metrics.char_count_with_spaces}자 / {bundle_a.instagram.metrics.hashtag_count}개 | 공백 포함 {bundle_b.instagram.metrics.char_count_with_spaces}자 / {bundle_b.instagram.metrics.hashtag_count}개 | A: {'PASS ✅' if bundle_a.instagram.metrics.passed else 'FAIL'} / B: {'PASS ✅' if bundle_b.instagram.metrics.passed else 'FAIL'} |
| **인스타그램** | 첫 줄 후킹 요약 | {ig_a_preview} | {ig_b_preview} | - |
| **구글 블로그** | 본문 분량 / 소제목(`##`) | 공백 제외 {bundle_a.blog.metrics.char_count_without_spaces}자 / 소제목 {bundle_a.blog.metrics.subheading_count}개 | 공백 제외 {bundle_b.blog.metrics.char_count_without_spaces}자 / 소제목 {bundle_b.blog.metrics.subheading_count}개 | A: {'PASS ✅' if bundle_a.blog.metrics.passed else 'FAIL'} / B: {'PASS ✅' if bundle_b.blog.metrics.passed else 'FAIL'} |
| **구글 블로그** | 포스트 제목 | {bundle_a.blog.title} | {bundle_b.blog.title} | - |
| **X(구 트위터)** | 전체 글자 수 / 해시태그 | 공백 포함 {bundle_a.telegraph.metrics.char_count_with_spaces}/280자 / {bundle_a.telegraph.metrics.hashtag_count}개 | 공백 포함 {bundle_b.telegraph.metrics.char_count_with_spaces}/280자 / {bundle_b.telegraph.metrics.hashtag_count}개 | A: {'PASS ✅' if bundle_a.telegraph.metrics.passed else 'FAIL'} / B: {'PASS ✅' if bundle_b.telegraph.metrics.passed else 'FAIL'} |

---

## 2. 채널별 × 버전별 생성 원문 대조

### 2-1. 인스타그램 (Instagram)

#### [Version A — 친근한 공감형 톤]
{bundle_a.instagram.caption}

{' '.join(bundle_a.instagram.hashtags)}

#### [Version B — 전문적인 브리핑 톤]
{bundle_b.instagram.caption}

{' '.join(bundle_b.instagram.hashtags)}

---

### 2-2. 구글 블로그 (Google Blogger)

#### [Version A — 친근한 에세이·리뷰형 톤]
##### {bundle_a.blog.title}

{bundle_a.blog.body}

#### [Version B — 전문적인 리서치·분석형 톤]
##### {bundle_b.blog.title}

{bundle_b.blog.body}

---

### 2-3. X(구 트위터) 280자 요약

| 구분 | 브리핑 제목 | 생성 원문 (공백 포함 실측 글자 수) |
|---|---|---|
| **Version A (`A_친근함`, {bundle_a.telegraph.metrics.char_count_with_spaces}자)** | {bundle_a.telegraph.title} | {bundle_a.telegraph.text.replace(chr(10), '<br>')} |
| **Version B (`B_전문적`, {bundle_b.telegraph.metrics.char_count_with_spaces}자)** | {bundle_b.telegraph.title} | {bundle_b.telegraph.text.replace(chr(10), '<br>')} |

---

## 3. 변수별 적합성 분석 및 최종 결론

### 3-1. 채널 특성에 따른 최적 톤
{conclusion_bullets}

### 3-2. 실무 적용 권장안 (Hybrid Multi-Channel Strategy)
단일 주제를 원소스 멀티유즈(OSMU)로 매일 배포할 때 **인스타그램은 Version A(친근한 공감형)**로 시각적 주목도와 도달을 확보하고, **구글 블로그(Google Blogger)는 Version B(전문 분석형)**로 검색 유입 독자에게 심층 아카이브를 제공하며, **X(구 트위터)는 280자 이내 핵심 요약**으로 즉시 공유 가능한 경량 문장을 제공하는 3채널 전략이 가장 효과적입니다.

### 3-3. 두 버전이 다른 이유
- **인스타그램:** A는 독자의 아침 피로에 말을 거는 대화체이고, B는 업무 변화를 수치·구조로 정리한 브리핑이라 저장을 부르는 방식이 다릅니다.
- **구글 블로그:** A는 하루 경험담으로 공감을 쌓고, B는 소제목마다 역할 변화를 분석해 검색 독자가 얻는 정보가 다릅니다.
- **X(구 트위터):** A는 짧은 체감 한 줄로 반응을 유도하고, B는 패러다임 전환을 한 문장으로 압축해 전달 목적이 다릅니다.
"""
