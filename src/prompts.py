"""Prompt templates for v1 (draft), v2 (revised), v3 (production), A/B testing, and visual prompt design across Instagram, Google Blogger, and Telegra.ph."""

from __future__ import annotations

from typing import Literal

ToneMode = Literal["default", "friendly_a", "professional_b"]

TONE_PROFILES: dict[ToneMode, dict[str, str]] = {
    "default": {
        "code": "기본(v3)",
        "label": "Default Optimal (v3)",
        "instagram_style": (
            "감각적이고 공감 가는 트렌디한 라이프스타일 에디터 톤. "
            "첫 줄에서 독자의 일상을 찌르는 질문이나 장면으로 시작하고, 짧은 호흡의 줄바꿈과 적절한 이모지(3~6개)를 활용하세요."
        ),
        "blog_style": (
            "Google Blogger 독자를 위한 실무 인사이트와 가독성을 겸비한 IT·비즈니스 칼럼니스트 톤. "
            "구체적인 업무 시나리오와 실질적인 변화를 설득력 있고 친절한 경어체(~합니다/~입니다)로 깊이 있게 풀어내세요."
        ),
        "telegraph_style": (
            "Telegra.ph 인스턴트 브리핑 독자를 위한 날카롭고 명료한 핵심 요약 큐레이터 톤. "
            "군더더기 인사말 없이 10초 안에 핵심 인사이트와 한 줄 결론이 파악되도록 밀도 있게 압축하세요."
        ),
    },
    "friendly_a": {
        "code": "A_친근함",
        "label": "Version A (Friendly & Conversational)",
        "instagram_style": (
            "친한 동료와 커피 마시며 수다 떠는 듯한 다정하고 유쾌한 대화형·공감형 톤(~해요/~거든요/~잖아요). "
            "일상 속 피로감에 깊이 공감하며 따뜻한 응원과 생동감 있는 이모지를 적극 활용하세요."
        ),
        "blog_style": (
            "옆자리 선배가 직접 겪은 하루를 솔직하고 따뜻하게 들려주는 Google Blogger 에세이형 리뷰 톤(~해요/~더라고요). "
            "딱딱한 용어 대신 체감되는 에피소드와 감정선, 쉽게 따라 할 수 있는 팁 중심으로 서술하세요."
        ),
        "telegraph_style": (
            "출퇴근길 메신저로 핵심만 다정하게 요약해 주는 친근한 브리핑 톤(~네요/~해봤어요). "
            "짧고 재치 있는 체감 한 마디로 공감을 유도하세요."
        ),
    },
    "professional_b": {
        "code": "B_전문적",
        "label": "Version B (Professional & Analytical)",
        "instagram_style": (
            "비즈니스 매거진 카드뉴스 요약처럼 정제되고 신뢰감 있는 전문 브리핑 톤(~합니다). "
            "감정적 수식어를 줄이고 핵심 변화 포인트 3가지를 명료한 구조로 제시하며 이모지는 최소한(1~3개)만 사용하세요."
        ),
        "blog_style": (
            "산업 리서치 애널리스트의 심층 Google Blogger 분석 리포트 톤(~합니다/~분석됩니다). "
            "워크플로우 전환 구조, 의사결정 자동화 메커니즘, 직무 역량의 재정의까지 체계적·논리적으로 분석하세요."
        ),
        "telegraph_style": (
            "이그제큐티브 모닝 브리프 스타일의 전문 요약 코멘터리 톤. "
            "패러다임 전환의 본질과 실무적 시사점을 단정하고 밀도 높은 문장으로 압축하세요."
        ),
    },
}


def build_v1_draft_prompt(topic: str) -> str:
    """v1 (Draft): Unconstrained simple instruction to expose baseline limitations."""
    return (
        f"주제: '{topic}'\n"
        "이 주제에 대해 인스타그램, 구글 블로그(Google Blogger), Telegra.ph 단문 브리핑 글을 각각 써줘.\n"
        "구분하기 쉽게 [인스타그램], [블로그], [텔레그래프] 표시만 붙여서 한 번에 작성해줘."
    )


def build_v2_revised_prompt(topic: str) -> str:
    """v2 (Revised): Explicit quantitative constraints without persona, hook rules, or strict JSON schema."""
    return (
        f"주제: '{topic}'\n\n"
        "아래 3개 퍼블리싱 채널 조건에 맞춰 콘텐츠를 각각 작성해 주세요.\n\n"
        "1. [인스타그램]\n"
        "- 본문 캡션은 공백 포함 200자~350자 사이로 작성\n"
        "- 이모지와 줄바꿈 포함\n"
        "- 마지막에 관련 해시태그 8~12개(목표 10개) 작성\n\n"
        "2. [블로그] (Google Blogger)\n"
        "- 제목 1줄 작성\n"
        "- 본문은 공백 제외 500자 이상(권장 800~1,200자)으로 작성\n"
        "- 마크다운 소제목(## )을 최소 3개 이상 포함하고 도입-본론-결론 구조로 작성\n\n"
        "3. [텔레그래프] (Telegra.ph 인스턴트 브리핑)\n"
        "- 해시태그 2~3개를 포함하여 전체 글자 수가 공백 포함 반드시 280자 이하가 되도록 핵심만 요약 작성\n\n"
        "출력 시 반드시 [인스타그램], [블로그], [텔레그래프] 헤더로 각 섹션을 구분해 주세요."
    )


def build_v3_final_prompt(topic: str, tone: ToneMode = "default", user_notes: str = "") -> str:
    """v3 (Final): Persona, target audience, hook structure, banned cliches, and strict JSON output."""
    profile = TONE_PROFILES[tone]
    notes_section = ""
    if user_notes and user_notes.strip():
        notes_section = (
            "\n[작성자 핵심 생각 · 초안 메모 (최우선 반영 필수)]\n"
            f"{user_notes.strip()}\n"
            "- 위 작성자 메모의 핵심 관점, 경험, 키워드, 주장을 반드시 3개 채널 원고의 중심 논조로 녹여내어 확장·작성하세요.\n"
        )
    return f"""당신은 10년 경력의 멀티채널 디지털 퍼블리싱 디렉터입니다.
입력된 하나의 주제를 각 채널(Instagram, Google Blogger, Telegra.ph)의 독자 소비 맥락과 글자 수 제약에 완벽히 최적화된 3종 콘텐츠로 변환하세요.

[입력 주제]
{topic}
{notes_section}
[현재 적용 톤 버전]
{profile["code"]} — {profile["label"]}

[공통 금지 사항]
- "안녕하세요, 오늘은 ~에 대해 알아보겠습니다" 같은 상투적이고 기계적인 서두 절대 금지
- 세 채널에서 동일한 첫 문장이나 동일한 문단 복제 금지
- 허위 통계 수치 날조 금지 (현실적인 업무 변화 시나리오로 구체화할 것)
- JSON 외의 마크다운 코드블록(```json)이나 부연 설명 출력 금지

[채널별 세부 설계 규격]
1. instagram (인스타그램 피드)
   - 페르소나 & 톤: {profile["instagram_style"]}
   - 타깃 독자: 모바일 피드를 빠르게 스크롤하는 2030·3040 직장인
   - 구조: [1줄 강렬한 후킹] → [빈 줄] → [공감 가는 변화 포인트 3가지(짧은 줄바꿈)] → [질문형 CTA 마무리]
   - 정량 제약:
     * caption (해시태그 제외 순수 본문): 공백 포함 200자 이상 340자 이하 (엄격 준수)
     * hashtags: 주제와 직결된 한국어·영문 혼합 해시태그 리스트 정확히 10개 (8~12개 허용, '#'으로 시작하고 공백 없음)

2. blog (Google Blogger 심층 블로그 포스트)
   - 페르소나 & 톤: {profile["blog_style"]}
   - 타깃 독자: 검색엔진을 통해 깊이 있는 업무 활용 인사이트와 구체적 적용 프레임워크를 얻고자 하는 독자
   - 구조:
     * title: 클릭을 유도하는 구체적이고 매력적인 블로그 제목 (마크다운 '#' 기호 제외 순수 텍스트)
     * body: 도입부(문제 제기 및 공감) → 본론 소제목 3개 이상(`## 소제목` 형식 필수) → 결론 및 실천 제언
   - 정량 제약:
     * body 분량: 공백 제외 글자 수 최소 650자 이상 ~ 1,150자 이하 (최소 기준인 공백 제외 500자를 여유 있게 상회할 것)
     * `## `로 시작하는 마크다운 H2 소제목을 반드시 3개 이상 포함할 것

3. telegraph (Telegra.ph 초단문 핵심 브리핑 아티클)
   - 페르소나 & 톤: {profile["telegraph_style"]}
   - 타깃 독자: 메신저·링크 프리뷰로 10초 안에 핵심 요약만 즉시 소비하는 바쁜 실무자
   - 구조:
     * title: 핵심을 관통하는 간결한 브리핑 헤드라인 (40자 이내)
     * text: [첫 문장 핵심 인사이트 선언] + [구체적 변화 키워드 2~3개 압축] + [해시태그 2~3개]
   - 정량 제약:
     * text 전체 길이(공백·줄바꿈·해시태그 모두 포함): 반드시 140자 이상 250자 이하로 작성하여 280자 상한을 절대 초과하지 말 것!

[출력 JSON 스키마]
반드시 아래 키 구조를 가진 유효한 JSON 객체만 반환하세요:
{{
  "instagram": {{
    "caption": "해시태그를 제외한 인스타그램 본문 캡션 (줄바꿈 \\n 포함, 200~340자)",
    "hashtags": ["#해시태그1", "#해시태그2", "... 총 10개"]
  }},
  "blog": {{
    "title": "구글 블로그 포스트 제목",
    "body": "## 첫 번째 소제목\\n본문... (공백 제외 650자 이상, ## 소제목 3개 이상 포함)"
  }},
  "telegraph": {{
    "title": "Telegra.ph 핵심 브리핑 제목",
    "text": "해시태그 2~3개가 이미 포함된 전체 250자 이하 핵심 요약 전문 #해시태그1 #해시태그2"
  }}
}}"""


def build_telegraph_shorten_prompt(topic: str, current_text: str, current_length: int, tone: ToneMode = "default") -> str:
    """Prompt to strictly compress a Telegra.ph micro-briefing that exceeded 280 characters or missed hashtag rules."""
    profile = TONE_PROFILES[tone]
    return f"""아래 Telegra.ph 단문 브리핑 초안이 제약 조건을 위반했습니다(현재 공백 포함 {current_length}자).
주제('{topic}')와 톤({profile["telegraph_style"]})을 유지하면서 반드시 아래 조건을 100% 만족하도록 다시 작성하세요.

[필수 통과 조건]
1. 공백, 줄바꿈, 이모지, 해시태그를 모두 합친 전체 글자 수가 반드시 230자 이하(절대 상한 280자 이하)여야 합니다.
2. 끝에 핵심 해시태그를 정확히 2개 또는 3개 포함해야 합니다(예: #AI에이전트 #직장인생산성).
3. JSON 객체 {{"text": "축약된 브리핑 전문"}} 형식으로만 응답하세요.

[기존 초안]
{current_text}"""


def build_instagram_repair_prompt(topic: str, current_caption: str, current_hashtags: list[str], tone: ToneMode = "default") -> str:
    """Prompt to repair Instagram caption length (200-350 chars) and hashtag count (8-12, target 10)."""
    profile = TONE_PROFILES[tone]
    return f"""아래 인스타그램 초안의 정량 제약을 정확히 보정하세요.
주제: {topic}
적용 톤: {profile["instagram_style"]}

[필수 통과 조건]
1. caption (해시태그 제외 순수 본문): 공백 포함 반드시 210자 이상 335자 이하로 조절하세요 (현재 {len(current_caption)}자).
2. hashtags: '#'으로 시작하고 공백이 없는 관련 해시태그를 정확히 10개 배열로 작성하세요 (현재 {len(current_hashtags)}개).
3. 이모지 3~6개와 가독성 좋은 줄바꿈을 유지하세요.
4. JSON 객체 {{"caption": "...", "hashtags": ["#...", "..."]}} 형식으로만 응답하세요.

[기존 캡션]
{current_caption}
[기존 해시태그]
{", ".join(current_hashtags)}"""


def build_blog_repair_prompt(topic: str, current_title: str, current_body: str, tone: ToneMode = "default") -> str:
    """Prompt to repair Google Blogger post body length (>=500 non-space chars) and H2 subheadings (>=3)."""
    profile = TONE_PROFILES[tone]
    non_space_len = len("".join(current_body.split()))
    return f"""아래 Google Blogger 본문이 정량 제약(공백 제외 500자 이상 + '## ' 소제목 3개 이상)을 충족하지 못했습니다(현재 공백 제외 {non_space_len}자).
주제('{topic}')와 톤({profile["blog_style"]})에 맞춰 내용을 보강하세요.

[필수 통과 조건]
1. title: 매력적인 제목 유지 또는 개선
2. body: 공백 제외 글자 수 반드시 750자 이상 1,150자 이하로 풍성하게 작성
3. body 안에 반드시 줄 시작이 `## `인 소제목을 최소 3개 이상 포함하고 도입-본론-결론 흐름을 갖출 것
4. JSON 객체 {{"title": "...", "body": "..."}} 형식으로만 응답하세요.

[기존 제목]
{current_title}
[기존 본문]
{current_body}"""


def build_visual_prompt_generator_instruction(topic: str, user_notes: str = "") -> str:
    """Prompt instructing the Gemini text model to craft an English visual prompt for the image model."""
    notes_hint = f'\nAuthor Key Notes / Context: "{user_notes.strip()[:300]}"' if user_notes and user_notes.strip() else ""
    return f"""You are a senior editorial art director for a global tech & lifestyle publication.
Convert the following Korean topic into ONE vivid, high-impact English image generation prompt suitable for a 16:9 hero banner across Instagram, Google Blogger, and Telegra.ph.

Korean Topic: "{topic}"{notes_hint}

Strict Requirements for your English prompt:
1. Composition & Style: Modern editorial illustration mixed with cinematic studio photography aesthetics, clean focal point, 16:9 widescreen framing, balanced negative space, warm natural morning sunlight blended with subtle futuristic holographic UI accents.
2. Subject: Depict a relatable modern scene matching the topic with sleek, abstract floating light-interfaces or clean visual metaphors (NO readable words).
3. STRICT NEGATIVE RULE: Explicitly instruct that there must be ZERO text, NO letters, NO numbers, NO Korean/English typography, NO watermarks, NO logos, and NO cluttered messy screens anywhere in the image.
4. Output ONLY the final English prompt paragraph (70-120 words), with no preamble or quotes."""
