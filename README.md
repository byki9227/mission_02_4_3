# OmniPost — AI 기반 멀티채널 콘텐츠 자동 생성 · 3대 퍼블릭 채널 실시간 발행 허브

**OmniPost**는 하나의 주제를 입력하면 **① 인스타그램 · 구글 블로그(Google Blogger) · Telegra.ph 맞춤형 텍스트 자동 생성 및 코드 레벨 제약 검증**, **② 2단계 영문 비주얼 프롬프트 기반 16:9 대표 이미지 생성**, **③ 친근한 톤(A) vs 전문적인 톤(B) 병렬 A/B 테스트**, **④ 외부 호스팅 없는 Notion 대표 이미지 직접 업로드 및 인라인 DB 자동 적재**, **⑤ 3대 무료 영구 채널 동시 공개 발행 및 Notion `발행URL` 자동 기록**까지 End-to-End로 수행하는 로컬 웹 기반 자동화 시스템입니다.

---

## 🔗 협업 도구(Notion) 및 3대 채널 실시간 발행 결과 링크

> **1. Notion 협업 아카이브 페이지 (보기 권한 링크):**
> - **Notion 웹 게시 URL (보기 권한):** https://painted-operation-83a.notion.site/OmniPost-AI-43f513d1bfbb80e18265f4fdda51e1f2
> - **공개 상태:** 로그인 없이 열람 가능. 페이지에 프로젝트 개요, 작업 과정 요약, 대표 이미지, 플랫폼별 결과물이 있습니다.
> - **협업 도구 화면 캡처 이미지:** `./결과물/협업도구페이지.png`
> - **실행 기록:** `./결과물/실행로그.md`, `./결과물/워크플로우실행.png`, `./결과물/대표이미지_미리보기.png`
>
> **2. 영구 공개 채널 실시간 발행(Live Publish) 검증 게시물:**
> - **📸 Channel 1 — Instagram 피드 (`@nfriend02`):** https://www.instagram.com/nfriend02/ (게시물: https://www.instagram.com/p/DhUb_S_H_w2/)
> - **📝 Channel 2 — Google Blogger (`OmniPost`):** https://omnipost-byki.blogspot.com
> - **⚡ Channel 3 — Telegra.ph 인스턴트 브리핑:** https://telegra.ph/2026-AI-%EC%97%90%EC%9D%B4%EC%A0%84%ED%8A%B8-%EB%B8%8C%EB%A6%AC%ED%95%91-12-24-3

---

## 🛠️ 사용 도구 및 기술 스택

| 구분 | 사용 도구 / 기술 | 상세 역할 |
|---|---|---|
| **AI 개발 에이전트** | **Google Antigravity** | 아키텍처 설계, 파이프라인 구현, 프롬프트 3단계 실험 및 E2E 자율 검증 |
| **텍스트 생성 AI** | **Google Gemini API** (`google-genai` SDK) | 실측 검증된 7개 모델 무지연 순차 폴백 + 직전 성공 모델 자동 고정(`Sticky Default`) |
| **이미지 생성 AI** | **Google Gemini Image API** (`google-genai` SDK) | 매 주제마다 새 16:9 대표 이미지 생성. Gemini 이미지 쿼터가 없으면 Unsplash(키 필요) 또는 Openverse 사진 폴백 |
| **웹 트리거 & 백엔드** | **Python 3 · FastAPI · Uvicorn** | 반응형 단일 웹 스튜디오(`http://127.0.0.1:8000`), 원클릭 자동 발행 및 1-Click OAuth 콜백 |
| **협업 도구 저장소** | **Notion REST API** (`requests`) | `Notion-Version: 2026-12-01` 3단계 Direct File Upload, 인라인 DB 적재 및 실시간 `발행상태`/`발행URL` 동기화 |
| **3대 실시간 발행 채널** | **Meta Graph v21 · Google Blogger API v3 · Telegra.ph API** | 영구 무료 공개 채널 3곳 병렬 게시 + ImgBB HTTPS JPEG 자동 변환 호스팅 |
| **품질·보안 검증** | **Pytest · Custom Security Scanner** | 채널별 글자 수·해시태그·소제목 검증 유닛 테스트 및 API 키/토큰/개인정보 노출 전수 검사 |

---

## 📂 저장소 폴더 구조

```text
.
├── README.md                      # 협업 도구 공유 링크, 3대 채널 연동 가이드, 실행 방법, 체크리스트
├── 워크플로우설명.md                # [산출물 1] 단계별 역할, 입출력 데이터 흐름, API 연결 명세
├── 워크플로우구조.png               # [산출물 1] 16:9 고해상도(1920x1080) OmniPost 아키텍처 다이어그램
├── 프롬프트템플릿.md                # [산출물 3] 최종 프롬프트 전문 + v1→v2→v3 실제 API 실행 정량 비교 기록
├── 워크플로우내보내기.json           # [선택 산출물] 파이프라인 단계·프롬프트 버전·검증 규칙 정의 JSON (키 마스킹)
├── 코랩세션리포트.md                # [세션 리포트] 코랩 세션 사전 과제(2장, 3-1 표, 4-3 점검) 작성본
├── 결과물/
│   ├── 인스타그램.md               # [산출물 2] 감각적 짧은 캡션(200~350자) + 해시태그 10개 + 검증 메타
│   ├── 블로그.md                   # [산출물 2] Google Blogger용 공백 제외 500자+ 본문 + ## 소제목 구조
│   ├── X_트위터.md                 # [산출물 2] X(구 트위터)용 공백 포함 280자 이내 요약 + 실측 글자수
│   ├── 텔레그래프.md               # Telegra.ph 발행용 280자 브리핑(같은 단문 제약)
│   ├── 실행로그.md                 # 주제 입력부터 Notion 저장까지의 실행 기록
│   ├── 대표이미지.png              # [산출물 2] 16:9 고해상도 SNS/블로그 대표 이미지
│   ├── 대표이미지_미리보기.png      # 스튜디오에서 확인한 대표 이미지 미리보기
│   ├── 워크플로우실행.png           # 주제 입력 화면 실행 캡처
│   ├── AB테스트_비교.md            # [보너스 과제] A(친근한 톤) vs B(전문적인 톤) 채널별 비교 및 적합성 결론
│   └── 협업도구페이지.png           # Notion 페이지 개요·작업 요약·인라인 DB 화면 캡처
├── src/
│   ├── config.py                  # .env 로드, 7개 검증 Gemini 모델 순환 폴백 및 3채널 발행 설정
│   ├── prompts.py                 # v1/v2/v3 프롬프트, A/B 톤 프로필, 자동 보정 및 비주얼 프롬프트 모듈
│   ├── gemini_service.py          # Sticky 무지연 폴백 텍스트·이미지 생성 및 채널별 정량 제약 보정
│   ├── notion_service.py          # Notion 상단 블록 초기화, 이미지 직접 업로드, 인라인 DB 및 발행URL 동기화
│   ├── exporter.py                # 결과물/*.md, 대표이미지.png, 워크플로우내보내기.json 자동 저장
│   ├── pipeline.py                # 생성 → Notion 적재 → 3대 채널 자동 공개 발행 End-to-End 오케스트레이션
│   ├── web_app.py                 # FastAPI 웹 스튜디오, Google Blogger 1-Click OAuth 및 병렬 발행 API
│   └── publishers/                # 3대 영구 퍼블릭 채널 실시간 발행 패키지
│       ├── base.py                # BasePublisher 추상 클래스, PublishRequest / PublishResult 모델
│       ├── image_host.py          # PNG→JPEG 자동 변환(비율 0.8~1.91 검증) + 단일 업로드 캐시 호스팅
│       ├── instagram_publisher.py # Meta Instagram Graph API v21.0 3단계(Container → 폴링 → Publish)
│       ├── blog_publisher.py      # Google Blogger API v3 발행기 (OAuth 2.0 자동 갱신 + 대표 이미지 삽입)
│       ├── telegraph_publisher.py # Telegra.ph API 발행기 (토큰 자동 발급 + 280자 핵심 브리핑 영구 아티클)
│       └── manager.py             # asyncio 3채널 병렬 발행 및 Notion 발행상태/발행URL 콜백 매니저
├── templates/
│   └── index.html                 # OmniPost 반응형 웹 트리거 & 원클릭 자동 발행 스튜디오 UI
├── icons/
│   ├── android/                   # Android 홈 화면·maskable 설치 아이콘
│   ├── ios/                       # iOS apple-touch-icon
│   ├── desktop/                   # 데스크톱 favicon · PWA 아이콘
│   └── master/                    # 1024px 원본 아이콘
├── static/
│   ├── manifest.webmanifest       # Android · iOS · 데스크톱 설치 매니페스트
│   └── sw.js                      # 앱 설치용 서비스 워커
├── scripts/
│   ├── run_prompt_experiment.py   # v1→v2→v3 프롬프트 실측 비교 및 프롬프트템플릿.md 자동 생성
│   ├── generate_diagram.py        # 한글 폰트 자동 탐색 기반 워크플로우구조.png 렌더링
│   ├── generate_install_icons.py  # Android · iOS · 데스크톱 설치 아이콘 생성
│   └── security_check.py          # 전 채널 API 키·토큰·이메일·민감 경로 노출 여부 전수 검사 스크립트
├── tests/
│   ├── test_validators.py         # 채널별 글자 수·해시태그·소제목 검증 및 Gemini 순차 폴백 유닛 테스트
│   └── test_publishers.py         # Instagram · Google Blogger · Telegra.ph Mock 및 Dry-Run 통합 테스트
├── requirements.txt
├── .env.example
└── .gitignore
```

---

## ⚡ 빠른 시작 및 매일 자동 누적 운영 방법

```bash
pip install -r requirements.txt
uvicorn src.web_app:app --reload
```
브라우저에서 **`http://127.0.0.1:8000`** 에 접속한 뒤 오늘의 주제를 입력하고 **`☑ 생성 완료 즉시 3대 채널 자동 공개 발행 & Notion URL 기록`** 을 켠 상태로 실행 버튼을 누르면:
1. **Instagram · Google Blogger · Telegra.ph** 맞춤형 원고 3종(+ A/B 비교본)과 **16:9 대표 이미지**가 생성되고,
2. **Notion 인라인 데이터베이스**에 오늘 날짜의 새 행이 누적 저장되며,
3. **3개 채널에 동시 공개 발행**된 뒤 각 게시물의 실제 공개 주소가 Notion 표의 `발행상태`(`발행완료`) · `발행URL` 컬럼에 자동 기록됩니다!

---

## 🌐 3대 무료 영구 채널 API 설정 요약

| 채널 | 필수 `.env` 항목 | 설정 방법 요약 |
|---|---|---|
| **📸 Instagram** | `IG_USER_ID`, `IG_ACCESS_TOKEN`, `IMGBB_API_KEY` | Meta for Developers 앱(통합 로그인 또는 Facebook 로그인) 장기 토큰 + ImgBB 무료 API 키 |
| **📝 Google Blogger** | `BLOGGER_CLIENT_ID`, `BLOGGER_CLIENT_SECRET` (`REFRESH_TOKEN`, `BLOG_ID` 자동 저장) | 1) https://www.blogger.com 에서 무료 블로그 1개 개설<br>2) Google Cloud Console에서 **Blogger API v3** 사용 설정 후 OAuth 클라이언트 ID(`웹 애플리케이션`, 승인된 리디렉션 URI: `http://127.0.0.1:8000/api/blogger/oauth/callback`) 생성<br>3) `.env`에 Client ID/Secret 입력 후 웹 UI 상단 **`🔗 Google Blogger 1-Click 계정 승인하기`** 클릭 시 영구 자동 연동! |
| **⚡ Telegra.ph** | `TELEGRAPH_ACCESS_TOKEN` *(자동 발급)* | 별도 가입 불필요 — 비워 두면 첫 실행 시 `api.telegra.ph/createAccount`로 영구 작성자 토큰이 자동 발급·저장됨 |

---

## ☁️ Vercel 배포 준비

이 저장소는 Vercel Python FastAPI 프리셋으로 배포할 수 있게 맞춰 두었습니다.

1. [Vercel New Project](https://vercel.com/new)에서 GitHub 저장소 `byki9227/mission_02_4_3`을 Import 합니다.
2. Framework Preset은 **FastAPI**, Root Directory는 저장소 루트를 유지합니다.
3. Environment Variables에 `.env.example`의 실제 값을 등록합니다. `.env` 파일은 업로드하지 않습니다.
4. Google Blogger를 쓴다면 OAuth 승인된 리디렉션 URI에  
   `https://<your-project>.vercel.app/api/blogger/oauth/callback` 을 추가하고,  
   `PUBLIC_BASE_URL=https://<your-project>.vercel.app` 또는 `BLOGGER_REDIRECT_URI`를 함께 넣습니다.
   코드는 `PUBLIC_BASE_URL`이 비어 있어도 `VERCEL_PROJECT_PRODUCTION_URL`을 우선 사용해 배포마다 바뀌는 `VERCEL_URL`로 OAuth가 흔들리지 않게 고정합니다.
5. Deploy 후 배포 URL에서 `templates/index.html` 스튜디오가 열리는지 확인합니다.

필수에 가까운 Vercel 환경변수:

- `GEMINI_API_KEY`, `NOTION_API_KEY`, `NOTION_PAGE_ID`
- 채널 발행 시 `IG_USER_ID`, `IG_ACCESS_TOKEN`, `IMGBB_API_KEY`
- `BLOGGER_CLIENT_ID`, `BLOGGER_CLIENT_SECRET`, `BLOGGER_REFRESH_TOKEN`, `BLOGGER_BLOG_ID`
- `TELEGRAPH_ACCESS_TOKEN` (비워 두면 첫 실행 시 발급을 시도합니다)

웹 스튜디오에는 **오늘의 AI 주제 3선**(선택 또는 직접 작성 후 3채널 배포)과 **배포 완료 목록** 메뉴가 있습니다.  
앱 설치 시 `icons/android`, `icons/ios`, `icons/desktop`의 아이콘이 사용되며, Chrome·Edge에서는 설치 가능할 때 상단 **앱 설치** 버튼이 나타납니다. iOS는 Safari의 **홈 화면에 추가**로 같은 아이콘이 적용됩니다.  
Google Blogger API 쓰기는 하루 1회 확인합니다. 토큰·네트워크 오류는 1시간 간격으로 최대 3회 재시도합니다. `posts.insert` 403처럼 새 글 작성만 막힌 경우에는 재시도가 제한을 연장할 수 있어 `BLOGGER_INSERT_BLOCKED_UNTIL`까지 새 글 API 호출을 멈추고, 그동안은 읽기·관리자 권한만 확인합니다. 제한이 풀리기 전에는 오늘 글을 포함해 Blogger API로 새 글을 다시 올리지 않습니다. 복구 뒤에는 하루 최대 2건만 API로 새 글을 올립니다. 72시간 이상 계속 막히면 Blogger 상태 배지 위에 말풍선이 나타납니다.

Vercel에서는 파일 쓰기가 `/tmp/omnipost`로 우회되며, 일괄 파이프라인은 백그라운드 스레드 대신 요청 안에서 완료됩니다.  
`.notion_state.json`이 없어도 `NOTION_CONSOLE_PAGE_ID`의 기존 My OmniPosting 페이지·아카이브 DB를 다시 찾아 히스토리와 임시저장을 복구하며, 기존 콘솔 블록을 지우지 않습니다.

---

## ✅ 과제 요구사항 및 평가 체크리스트

- [x] **1. 입력 및 트리거:** FastAPI 반응형 웹 스튜디오(`http://127.0.0.1:8000`) 주제 입력 및 즉시 실행 트리거
- [x] **2. 3개 채널 맞춤형 텍스트 생성:** 인스타그램(200~350자 캡션 + 해시태그 10개), 구글 블로그(공백 제외 500자+ + `##` 소제목 3개+), X(구 트위터, 공백 포함 280자 이하 요약)
- [x] **3. 주제 맞춤형 대표 이미지 생성:** 2단계 영문 비주얼 프롬프트 + 16:9 고해상도 `결과물/대표이미지.png` 생성
- [x] **4. Notion 자동 저장 및 발행URL 역동기화:** 프로젝트 개요 + 작업 요약 + Direct File Upload 대표 이미지 + 인라인 DB 누적 적재 및 `발행URL` 자동 기록
- [x] **5. 프롬프트 템플릿 및 고도화 기록:** `v1 → v2 → v3` 실측 정량 비교 수록 (`프롬프트템플릿.md`)
- [x] **6. 보너스 과제 (A/B 테스트):** 친근한 톤(`A_친근함`) vs 전문적인 톤(`B_전문적`) 병렬 생성 및 적합성 결론 (`결과물/AB테스트_비교.md`)
- [x] **7. 보안 및 테스트 검증:** `pytest` 10개 전체 통과 및 전 파일 시크릿·계정 노출 `0건` 검증 완료
