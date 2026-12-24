"""Render high-resolution 16:9 (1920x1080) workflow architecture diagram (워크플로우구조.png) with Korean font discovery."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent


def find_korean_fonts() -> tuple[str, str]:
    """Locate crisp Korean regular and bold TrueType/OpenType fonts across Windows, macOS, and Linux."""
    candidates = [
        ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/malgunbd.ttf"),
        ("C:/Windows/Fonts/NanumGothic.ttf", "C:/Windows/Fonts/NanumGothicBold.ttf"),
        ("/System/Library/Fonts/AppleSDGothicNeo.ttc", "/System/Library/Fonts/AppleSDGothicNeo.ttc"),
        ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ]
    for reg, bold in candidates:
        if Path(reg).exists():
            bold_path = bold if Path(bold).exists() else reg
            return reg, bold_path
    raise FileNotFoundError("No Korean font found on system.")


def draw_arrow(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    color: tuple[int, int, int] = (148, 163, 184),
    width: int = 4,
    head_len: int = 14,
) -> None:
    """Draw a clean directional line with a filled triangular arrowhead."""
    draw.line([start, end], fill=color, width=width)
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    left = (
        end[0] - head_len * math.cos(angle - math.pi / 6),
        end[1] - head_len * math.sin(angle - math.pi / 6),
    )
    right = (
        end[0] - head_len * math.cos(angle + math.pi / 6),
        end[1] - head_len * math.sin(angle + math.pi / 6),
    )
    draw.polygon([end, left, right], fill=color)


def draw_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    *,
    bg: tuple[int, int, int],
    border: tuple[int, int, int],
    accent: tuple[int, int, int],
    badge_text: str,
    title: str,
    lines: list[str],
    fonts: dict[str, ImageFont.FreeTypeFont],
) -> None:
    """Render a modern rounded architecture node card with top accent bar and bullet lines."""
    x1, y1, x2, y2 = box
    draw.rounded_rectangle(box, radius=20, fill=bg, outline=border, width=2)
    # Top accent pill sized dynamically to badge_text
    badge_bbox = draw.textbbox((0, 0), badge_text, font=fonts["badge"])
    pill_w = max(125, (badge_bbox[2] - badge_bbox[0]) + 32)
    draw.rounded_rectangle((x1 + 20, y1 + 18, x1 + 20 + pill_w, y1 + 48), radius=10, fill=accent)
    draw.text((x1 + 36, y1 + 22), badge_text, font=fonts["badge"], fill=(255, 255, 255))
    draw.text((x1 + 20, y1 + 60), title, font=fonts["card_title"], fill=(248, 250, 252))

    cursor_y = y1 + 104
    for line in lines:
        draw.text((x1 + 22, cursor_y), line, font=fonts["body"], fill=(203, 213, 225))
        cursor_y += 30


def generate_workflow_diagram(output_path: Path | None = None) -> Path:
    target = output_path or (ROOT_DIR / "워크플로우구조.png")
    reg_path, bold_path = find_korean_fonts()

    fonts = {
        "header": ImageFont.truetype(bold_path, 38),
        "subheader": ImageFont.truetype(reg_path, 20),
        "section": ImageFont.truetype(bold_path, 22),
        "card_title": ImageFont.truetype(bold_path, 24),
        "badge": ImageFont.truetype(bold_path, 16),
        "body": ImageFont.truetype(reg_path, 18),
        "small": ImageFont.truetype(reg_path, 16),
        "small_bold": ImageFont.truetype(bold_path, 16),
    }

    width, height = 1920, 1080
    img = Image.new("RGB", (width, height), (11, 17, 32))
    draw = ImageDraw.Draw(img)

    # Subtle background grid container
    draw.rounded_rectangle((36, 30, 1884, 1050), radius=28, fill=(15, 23, 42), outline=(30, 41, 59), width=2)

    # Header banner
    draw.rounded_rectangle((68, 56, 1852, 168), radius=20, fill=(23, 33, 58), outline=(51, 65, 85), width=2)
    draw.text(
        (96, 74),
        "OmniPost — AI 기반 소셜 미디어 콘텐츠 자동화 워크플로우",
        font=fonts["header"],
        fill=(248, 250, 252),
    )
    draw.text(
        (98, 126),
        "OmniPost Multi-Channel Hub  |  FastAPI Web UI  ·  Google Gemini API  ·  Code Validator  ·  Notion Direct Upload  ·  Real-time Publisher",
        font=fonts["subheader"],
        fill=(148, 163, 184),
    )

    # Stage 1: Input & Trigger (Left Column)
    draw_card(
        draw,
        (68, 210, 430, 560),
        bg=(24, 34, 56),
        border=(99, 102, 241),
        accent=(79, 70, 229),
        badge_text="STAGE 1",
        title="입력 및 웹 트리거",
        lines=[
            "• FastAPI 서버 (127.0.0.1:8000)",
            "• 반응형 단일 웹 폼 (index.html)",
            "• 입력 1: 콘텐츠 주제 텍스트",
            "• 입력 2: A/B 테스트 활성화 토글",
            "• POST /api/run 비동기 작업 기동",
            "• 실시간 진행률 & 로그 스트리밍",
            "• 파이프라인 오케스트레이터 호출",
            "  (src/pipeline.py)",
        ],
        fonts=fonts,
    )

    # Configuration & Security Card (Bottom Left)
    draw_card(
        draw,
        (68, 600, 430, 910),
        bg=(22, 30, 46),
        border=(71, 85, 105),
        accent=(51, 65, 85),
        badge_text="CONFIG & SEC",
        title="환경 설정 및 보안 가드",
        lines=[
            "• .env 단일 키 통합 로드 (config.py)",
            "• GEMINI_API_KEY / NOTION_API_KEY",
            "• .notion_state.json 중복 생성 방지",
            "• 워크플로우내보내기.json 키 마스킹",
            "• security_check.py 민감정보 스캔",
            "• pytest 유닛 테스트 검증 체계",
        ],
        fonts=fonts,
    )

    # Stage 2: Gemini Text Generation + Parallel A/B (Center Top)
    draw_card(
        draw,
        (495, 210, 1005, 560),
        bg=(24, 38, 62),
        border=(56, 189, 248),
        accent=(2, 132, 199),
        badge_text="STAGE 2A",
        title="3대 채널 텍스트 & A/B 병렬 생성",
        lines=[
            "• 7개 검증 모델 무지연 순차 폴백 (Sticky)",
            "• 프롬프트 v3: 페르소나 + 후킹 + 금지어",
            "• Strict JSON 출력 (application/json)",
            "  ① 인스타그램: 공감 캡션 + 해시태그 10개",
            "  ② 구글 블로그: 제목 + 본문 500자+ + ##",
            "  ③ Telegra.ph: 핵심 브리핑 280자 이내",
            "• 보너스 A/B 병렬 실행 (ThreadPoolExecutor)",
            "  - Version A(친근함) vs Version B(전문적)",
        ],
        fonts=fonts,
    )

    # Stage 2B: Hero Image 2-Step Engine (Center Bottom)
    draw_card(
        draw,
        (495, 600, 1005, 910),
        bg=(28, 34, 62),
        border=(168, 85, 247),
        accent=(147, 51, 234),
        badge_text="STAGE 2B",
        title="2단계 대표 이미지 생성 및 최적화",
        lines=[
            "• Step 1: 한국어 주제 → 영문 비주얼 프롬프트",
            "  (에디토리얼 구도 + 이미지 내 글자 삽입 금지)",
            "• Step 2: gemini-3.1-flash-image (폴백: 2.5)",
            "  response_modalities=['IMAGE'], 16:9 비율",
            "• Step 3: Pillow PNG 무손실 최적화 (<=4MB)",
            "  Notion 무료 플랜 5MB 업로드 제한 완벽 대응",
        ],
        fonts=fonts,
    )

    # Stage 3: Code-Level Constraint Validator (Middle-Right Top)
    draw_card(
        draw,
        (1070, 210, 1430, 560),
        bg=(20, 42, 46),
        border=(16, 185, 129),
        accent=(5, 150, 105),
        badge_text="STAGE 3",
        title="코드 레벨 제약 검증·보정",
        lines=[
            "• 인스타: 200~350자 & 태그 8~12개",
            "• 구글 블로그: 공백제외 500자+ & ## 3개+",
            "• Telegra.ph: 공백포함 <= 280자 검사",
            "• 위반 감지 시 자동 보정 재호출 루프:",
            "  - build_telegraph_shorten_prompt()",
            "  - build_blog_repair_prompt() 보강",
            "  - build_instagram_repair_prompt()",
            "• 100% 통과 원고만 저장·발행으로 전달",
        ],
        fonts=fonts,
    )

    # Stage 4A: Notion Direct Upload & Inline DB (Right Top)
    draw_card(
        draw,
        (1495, 210, 1852, 595),
        bg=(32, 34, 54),
        border=(245, 158, 11),
        accent=(217, 119, 6),
        badge_text="STAGE 4A",
        title="Notion 적재 & 3채널 자동 발행",
        lines=[
            "• Notion-Version: 2026-12-01",
            "• Direct Upload 이미지 + 인라인 DB",
            "• 3대 영구 공개 채널 실시간 병렬 발행:",
            "  1. Instagram (Meta Graph v21)",
            "  2. Google Blogger (Blogger API v3)",
            "  3. Telegra.ph (Instant Article API)",
            "• 발행 완료 즉시 Notion 표의",
            "  발행상태·발행URL 컬럼 자동 기록!",
        ],
        fonts=fonts,
    )

    # Stage 4B: Local Deliverables Exporter (Right Bottom)
    draw_card(
        draw,
        (1070, 625, 1852, 910),
        bg=(24, 34, 52),
        border=(96, 165, 250),
        accent=(37, 99, 235),
        badge_text="STAGE 4B",
        title="과제 제출용 산출물 자동 패키징 (src/exporter.py)",
        lines=[
            "• 결과물/인스타그램.md (캡션+태그 10개)  |  • 결과물/대표이미지.png (16:9 PNG)",
            "• 결과물/블로그.md (구글 블로그 500자+)  |  • 결과물/AB테스트_비교.md (A/B 분석)",
            "• 결과물/텔레그래프.md (280자 브리핑)    |  • 프롬프트템플릿.md · 워크플로우내보내기.json",
            "• 모든 산출물에 생성 모델 · 실측 글자 수 · 검증 PASS 메타데이터 자동 기록",
        ],
        fonts=fonts,
    )

    # Connecting Arrows
    # Stage 1 -> Stage 2A & Stage 2B
    draw_arrow(draw, (430, 360), (493, 360), color=(129, 140, 248), width=5)
    draw.line([(462, 360), (462, 740)], fill=(168, 85, 247), width=4)
    draw_arrow(draw, (462, 740), (493, 740), color=(168, 85, 247), width=4)

    # Config -> Stage 1
    draw_arrow(draw, (249, 600), (249, 563), color=(100, 116, 139), width=3)

    # Stage 2A -> Stage 3 (Validation)
    draw_arrow(draw, (1005, 360), (1068, 360), color=(56, 189, 248), width=5)

    # Self-repair feedback loop arrow above Stage 3 -> Stage 2A
    draw.line([(1250, 210), (1250, 186), (750, 186)], fill=(52, 211, 153), width=3)
    draw_arrow(draw, (750, 186), (750, 208), color=(52, 211, 153), width=3)
    draw.text((875, 165), "제약 위반 시 자동 보정 프롬프트 재호출 (Auto-Repair Loop)", font=fonts["small_bold"], fill=(110, 231, 183))

    # Stage 3 -> Stage 4A (Notion)
    draw_arrow(draw, (1430, 360), (1493, 360), color=(16, 185, 129), width=5)

    # Stage 3 -> Stage 4B (Local Exporter)
    draw_arrow(draw, (1250, 560), (1250, 622), color=(96, 165, 250), width=4)

    # Stage 2B (Image) -> Stage 4B & Stage 4A
    draw_arrow(draw, (1005, 760), (1068, 760), color=(192, 132, 252), width=5)
    draw.line([(1038, 760), (1038, 585), (1462, 585), (1462, 470)], fill=(245, 158, 11), width=4)
    draw_arrow(draw, (1462, 470), (1493, 470), color=(245, 158, 11), width=4)

    # Footer Legend Bar
    draw.rounded_rectangle((68, 945, 1852, 1020), radius=16, fill=(19, 28, 46), outline=(51, 65, 85), width=1)
    draw.text(
        (92, 971),
        "데이터 흐름 요약: [1] 웹 폼 주제 입력  →  [2] Gemini v3 텍스트·A/B 병렬 생성 + 2단계 16:9 이미지 생성  →  [3] 글자수·해시태그·소제목 코드 검증  →  [4] Notion Direct Upload & 인라인 DB + 산출물 저장",
        font=fonts["small_bold"],
        fill=(226, 232, 240),
    )

    img.save(target, format="PNG", optimize=True)
    print(f"Generated 16:9 workflow diagram ({width}x{height}): {target}")
    return target


if __name__ == "__main__":
    generate_workflow_diagram()
