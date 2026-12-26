"""Meta Instagram Graph API v21.0 publisher (JPEG hosting -> Media Container -> Status Polling -> Media Publish)."""

from __future__ import annotations

import time
from typing import Any

import requests

from src.config import Settings
from src.publishers.base import BasePublisher, PublishRequest, PublishResult
from src.publishers.image_host import PublicImageHost

FB_GRAPH_API_BASE = "https://graph.facebook.com/v21.0"
IG_GRAPH_API_BASE = "https://graph.instagram.com/v21.0"
IG_MAX_CAPTION_LENGTH = 2200


IG_API_BLOCKED_MESSAGE = (
    "Meta가 Instagram API 접근을 차단했습니다. "
    "https://developers.facebook.com 에 로그인해 개발자 계정 확인 또는 앱 알림을 완료한 뒤 다시 배포해 주세요. "
    "(code 200, subcode 5258005)"
)


def resolve_instagram_graph_base(access_token: str) -> str:
    """Route IG-login tokens (IGAA.../IGQV...) to graph.instagram.com and FB-login tokens (EAA...) to graph.facebook.com."""
    token = (access_token or "").strip()
    if token.startswith("IG"):
        return IG_GRAPH_API_BASE
    return FB_GRAPH_API_BASE


def describe_instagram_graph_error(response: Any, action: str) -> str:
    """Turn a Graph API error payload into a short, actionable publish message."""
    status = getattr(response, "status_code", "?")
    payload: dict[str, Any] = {}
    try:
        parsed = response.json()
        if isinstance(parsed, dict):
            payload = parsed
    except Exception:  # noqa: BLE001
        payload = {}
    error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    message = str(error.get("message") or getattr(response, "text", "") or "").strip()
    code = error.get("code")
    subcode = error.get("error_subcode")
    if subcode == 5258005 or "API access blocked" in message:
        return IG_API_BLOCKED_MESSAGE
    detail = message[:250] if message else "응답 본문 없음"
    code_bits = []
    if code is not None:
        code_bits.append(f"code {code}")
    if subcode is not None:
        code_bits.append(f"subcode {subcode}")
    suffix = f" ({', '.join(code_bits)})" if code_bits else ""
    return f"{action} ({status}){suffix}: {detail}"


class InstagramPublisher(BasePublisher):
    """Publish image + caption to an Instagram Business/Creator account via Meta Graph API v21.0."""

    platform_name = "instagram"
    provider_name = "meta_graph_v21"

    def __init__(
        self,
        settings: Settings,
        *,
        image_host: PublicImageHost | None = None,
        session: requests.Session | None = None,
        poll_interval_sec: float = 2.0,
        poll_timeout_sec: float = 30.0,
    ) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.image_host = image_host or PublicImageHost(settings, session=self.session)
        self.poll_interval_sec = poll_interval_sec
        self.poll_timeout_sec = poll_timeout_sec

    def check_credentials(self) -> tuple[bool, list[str]]:
        missing: list[str] = []
        if not self.settings.ig_user_id:
            missing.append("IG_USER_ID")
        if not self.settings.ig_access_token:
            missing.append("IG_ACCESS_TOKEN")
        _, host_missing = self.image_host.check_credentials()
        for key in host_missing:
            if key not in missing:
                missing.append(key)
        return len(missing) == 0, missing

    def probe_api_access(self) -> dict[str, Any]:
        """Check whether the configured Instagram token can currently call Graph API."""
        configured, missing = self.check_credentials()
        result: dict[str, Any] = {
            "configured": configured,
            "api_ok": False,
            "api_blocked": False,
            "api_error": "",
            "username": "",
        }
        if not configured:
            result["api_error"] = f"미설정 키: {', '.join(missing)}"
            return result
        api_base = resolve_instagram_graph_base(self.settings.ig_access_token)
        try:
            resp = self.session.get(
                f"{api_base}/{self.settings.ig_user_id}",
                params={"fields": "id,username", "access_token": self.settings.ig_access_token},
                timeout=8,
            )
        except Exception as exc:  # noqa: BLE001
            result["api_error"] = f"Instagram API 연결 확인 실패: {exc}"
            return result
        if resp.status_code >= 400:
            message = describe_instagram_graph_error(resp, "Instagram API 연결 확인 실패")
            result["api_error"] = message
            result["api_blocked"] = message == IG_API_BLOCKED_MESSAGE
            return result
        payload = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:  # noqa: BLE001
            payload = {}
        result["api_ok"] = True
        result["username"] = str(payload.get("username") or "")
        return result

    def publish(self, request: PublishRequest) -> PublishResult:
        started = time.perf_counter()
        configured, missing = self.check_credentials()
        diagnostics: dict[str, Any] = {
            "credentials_configured": configured,
            "missing_keys": missing,
        }

        try:
            caption = (request.text or "").strip()
            if not caption:
                raise ValueError("Instagram caption cannot be empty.")
            if len(caption) > IG_MAX_CAPTION_LENGTH:
                raise ValueError(f"Instagram caption exceeds {IG_MAX_CAPTION_LENGTH} characters ({len(caption)}).")
            if not request.image_path:
                raise ValueError("Instagram publishing requires an image_path.")

            diagnostics["caption_length"] = len(caption)

            # Step 1: Convert PNG -> validated RGB JPEG (aspect ratio 0.8~1.91, <=8MB) and host public HTTPS URL
            public_jpeg_url, host_diag = self.image_host.upload_for_instagram(
                request.image_path,
                dry_run=request.dry_run,
            )
            diagnostics.update(host_diag)

            if request.dry_run:
                elapsed = int((time.perf_counter() - started) * 1000)
                cred_note = "인증 키 설정 완료" if configured else f"미설정 키({', '.join(missing)})"
                return PublishResult(
                    platform=self.platform_name,
                    provider=self.provider_name,
                    success=True,
                    dry_run=True,
                    published_url="https://www.instagram.com/p/DRYRUN_IG_PREVIEW/",
                    post_id="dryrun_ig_001",
                    message=(
                        f"[Dry-Run 검증 통과] 캡션 {len(caption)}자 · JPEG 변환({host_diag['jpeg_dimensions']}, "
                        f"비율 {host_diag['aspect_ratio']}) · {cred_note}"
                    ),
                    elapsed_ms=elapsed,
                    diagnostics=diagnostics,
                )

            if not configured:
                raise RuntimeError(f"Instagram / Image Host credentials missing in .env: {', '.join(missing)}")

            ig_user_id = self.settings.ig_user_id
            token = self.settings.ig_access_token
            api_base = resolve_instagram_graph_base(token)
            diagnostics["graph_api_base"] = api_base

            # Step 2: Create Media Container
            container_resp = self.session.post(
                f"{api_base}/{ig_user_id}/media",
                data={
                    "image_url": public_jpeg_url,
                    "caption": caption,
                    "access_token": token,
                },
                timeout=30,
            )
            if container_resp.status_code >= 400:
                raise RuntimeError(describe_instagram_graph_error(container_resp, "Instagram 미디어 컨테이너 생성 실패"))
            creation_id = str(container_resp.json().get("id") or "")
            if not creation_id:
                raise RuntimeError("Instagram /media endpoint did not return creation_id.")
            diagnostics["creation_id"] = creation_id

            # Step 3: Poll container status until FINISHED
            deadline = time.monotonic() + self.poll_timeout_sec
            last_status = "IN_PROGRESS"
            while time.monotonic() <= deadline:
                status_resp = self.session.get(
                    f"{api_base}/{creation_id}",
                    params={"fields": "status_code", "access_token": token},
                    timeout=20,
                )
                if status_resp.status_code >= 400:
                    raise RuntimeError(describe_instagram_graph_error(status_resp, "Instagram 컨테이너 상태 확인 실패"))
                last_status = str(status_resp.json().get("status_code") or "FINISHED").upper()
                diagnostics["container_status"] = last_status
                if last_status == "FINISHED":
                    break
                if last_status in {"ERROR", "EXPIRED"}:
                    raise RuntimeError(f"Instagram media container failed with status_code={last_status}")
                time.sleep(self.poll_interval_sec)

            if last_status != "FINISHED":
                raise TimeoutError(
                    f"Instagram media container {creation_id} did not reach FINISHED within {self.poll_timeout_sec}s"
                )

            # Step 4: Publish Media Container
            publish_resp = self.session.post(
                f"{api_base}/{ig_user_id}/media_publish",
                data={"creation_id": creation_id, "access_token": token},
                timeout=30,
            )
            if publish_resp.status_code >= 400:
                raise RuntimeError(describe_instagram_graph_error(publish_resp, "Instagram 피드 발행 실패"))
            media_id = str(publish_resp.json().get("id") or "")
            if not media_id:
                raise RuntimeError("Instagram /media_publish did not return media_id.")
            diagnostics["media_id"] = media_id

            # Step 5: Fetch published permalink
            permalink = "https://www.instagram.com/"
            perm_resp = self.session.get(
                f"{api_base}/{media_id}",
                params={"fields": "permalink", "access_token": token},
                timeout=20,
            )
            if perm_resp.status_code < 400:
                permalink = str(perm_resp.json().get("permalink") or permalink)

            elapsed = int((time.perf_counter() - started) * 1000)
            return PublishResult(
                platform=self.platform_name,
                provider=self.provider_name,
                success=True,
                dry_run=False,
                published_url=permalink,
                post_id=media_id,
                message="인스타그램 피드 실시간 발행 완료",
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
                message="인스타그램 발행 실패",
                elapsed_ms=elapsed,
                diagnostics=diagnostics,
            )
