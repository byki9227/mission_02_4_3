"""Unit tests for 3-channel validators (Instagram, Google Blogger, Telegra.ph), Gemini sticky failover, and Notion ID normalization."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.config import Settings, VERIFIED_TEXT_MODELS, load_last_successful_model, normalize_notion_id
from src.gemini_service import (
    GeminiContentService,
    count_h2_subheadings,
    count_non_space_chars,
    enforce_telegraph_hard_limit,
    extract_hashtags,
    normalize_hashtags,
    validate_blog_content,
    validate_instagram_content,
    validate_telegraph_content,
)


def test_instagram_validation_pass_and_boundaries() -> None:
    valid_caption = (
        "출근길 지하철에서 오늘 할 일 목록 정리하느라 벌써 지치지 않으셨나요? ☕\n\n"
        "2026년엔 AI 에이전트가 밤사이 밀린 이메일 핵심 브리핑부터 오전 회의록 요약, 부서 간 일정 조율까지 미리 끝내둡니다.\n"
        "단순 반복 업무가 사라진 자리에 기획과 아이디어, 그리고 진짜 내 성장을 채우는 하루가 시작됩니다.\n\n"
        "오늘 칼퇴 후 생긴 여유 시간, 여러분은 어떤 일로 채우고 싶으신가요? 댓글로 공유해 주세요! ✨"
    )
    assert 200 <= len(valid_caption) <= 350
    tags = [f"#태그{i}" for i in range(1, 11)]

    result = validate_instagram_content(valid_caption, tags)
    assert result.passed is True
    assert result.hashtag_count == 10
    assert result.has_line_breaks is True

    short_result = validate_instagram_content("짧은 캡션입니다.\n줄바꿈은 있어요.", tags)
    assert short_result.passed is False

    few_tags_result = validate_instagram_content(valid_caption, ["#AI", "#직장인"])
    assert few_tags_result.passed is False

    single_line = valid_caption.replace("\n", " ")
    no_break_result = validate_instagram_content(single_line, tags)
    assert no_break_result.passed is False


def test_blog_validation_pass_and_failures() -> None:
    section_paragraph = (
        "AI 에이전트는 단순 질의응답 챗봇을 넘어 사용자의 캘린더, 이메일, 문서 도구를 스스로 연결하고 실행합니다. "
        "직장인은 매일 아침 수십 통의 메일을 읽는 대신 에이전트가 우선순위를 분류해 준 핵심 의사결정 안건만 검토하게 됩니다. "
    )
    valid_body = (
        f"도입부: {section_paragraph}\n\n"
        f"## 1. 출근 직후 30분 루틴의 자동화\n{section_paragraph * 2}\n\n"
        f"## 2. 회의록 작성에서 실행 과제 추적까지\n{section_paragraph * 2}\n\n"
        f"## 3. 직장인 핵심 역량의 재정의\n{section_paragraph * 2}\n"
    )
    assert count_non_space_chars(valid_body) >= 500
    assert count_h2_subheadings(valid_body) == 3

    result = validate_blog_content("2026년 AI 에이전트가 바꾸는 직장인의 하루", valid_body)
    assert result.passed is True
    assert result.subheading_count == 3
    assert result.char_count_without_spaces >= 500

    two_headings_body = valid_body.replace("## 3.", "### 3.")
    assert validate_blog_content("제목", two_headings_body).passed is False

    short_body = "## 소제목1\n짧은글\n## 소제목2\n짧은글\n## 소제목3\n짧은글"
    assert validate_blog_content("제목", short_body).passed is False


def test_telegraph_validation_and_hard_limit_guard() -> None:
    valid_brief = (
        "2026년 직장인의 아침은 메일함 정리가 아니라 AI 에이전트의 브리핑 승인으로 시작됩니다. "
        "회의 요약·일정 조율·초안 작성은 위임하고 사람은 방향성과 의사결정에 집중하는 시대! "
        "#AI에이전트 #직장인생산성 #스마트워크"
    )
    assert len(valid_brief) <= 280
    result = validate_telegraph_content(valid_brief)
    assert result.passed is True
    assert result.hashtag_count == 3

    overlong_brief = ("장문의 Telegra.ph 브리핑 초안 텍스트입니다. " * 22) + "#AI #업무자동화 #트렌드 #초과태그"
    assert len(overlong_brief) > 280
    assert validate_telegraph_content(overlong_brief).passed is False

    repaired = enforce_telegraph_hard_limit(overlong_brief, topic="2026년 AI 에이전트가 바꾸는 직장인의 하루")
    repaired_res = validate_telegraph_content(repaired)
    assert len(repaired) <= 280
    assert repaired_res.passed is True
    assert 2 <= repaired_res.hashtag_count <= 3


def test_hashtag_extraction_and_notion_id_normalization() -> None:
    tags = normalize_hashtags(["AI에이전트", "#직장인", "#직장인", "#스마트 워크"])
    assert tags == ["#AI에이전트", "#직장인", "#스마트워크"]
    assert extract_hashtags("오늘의 핵심 #AI에이전트 그리고 #생산성!") == ["#AI에이전트", "#생산성"]

    raw_url = "https://www.notion.so/myworkspace/AI-Content-Page-1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d?pvs=4"
    assert normalize_notion_id(raw_url) == "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d"


def test_sequential_failover_and_sticky_last_succeeded_default(tmp_path: Path) -> None:
    assert len(VERIFIED_TEXT_MODELS) >= 6
    temp_state = tmp_path / ".gemini_model_state.json"

    settings = Settings(
        gemini_api_key="dummy-test-key",
        gemini_text_model=VERIFIED_TEXT_MODELS[0],
        gemini_text_fallback_models=VERIFIED_TEXT_MODELS[1:],
        gemini_image_model="gemini-3.1-flash-image",
        gemini_image_fallback_model="gemini-2.5-flash-image",
        notion_api_key="dummy-notion-key",
        notion_page_id="1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        notion_version="2026-12-01",
    )

    service = GeminiContentService(settings, model_state_path=temp_state)
    call_log: list[tuple[str, str | None]] = []

    def fake_generate_content(*, model: str, contents: str, config: object) -> object:
        mime = getattr(config, "response_mime_type", None)
        call_log.append((model, mime))
        if model in (VERIFIED_TEXT_MODELS[0], VERIFIED_TEXT_MODELS[1]):
            raise RuntimeError("503 UNAVAILABLE: model experiencing high demand")
        return SimpleNamespace(text='{"ok": true}')

    service.client = SimpleNamespace(models=SimpleNamespace(generate_content=fake_generate_content))

    text_out, used_model = service.generate_text_raw("test prompt", json_mode=True)
    assert text_out == '{"ok": true}'
    assert used_model == VERIFIED_TEXT_MODELS[2]
    assert [m for m, _ in call_log] == [
        VERIFIED_TEXT_MODELS[0],
        VERIFIED_TEXT_MODELS[1],
        VERIFIED_TEXT_MODELS[2],
    ]
    assert load_last_successful_model(state_path=temp_state) == VERIFIED_TEXT_MODELS[2]

    restarted_service = GeminiContentService(settings, model_state_path=temp_state)
    new_ring = restarted_service._text_model_candidates()
    assert new_ring[0] == VERIFIED_TEXT_MODELS[2]
    assert new_ring[1] == VERIFIED_TEXT_MODELS[3]
