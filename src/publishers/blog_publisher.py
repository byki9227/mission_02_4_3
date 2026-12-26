"""Google Blogger API v3 publisher (permanent public blog with OAuth 2.0 auto-refresh, auto Blog ID, and hero image)."""

from __future__ import annotations

import html
import re
import time
from typing import Any
from urllib.parse import urlencode

import markdown
import requests

from src.blogger_insert_guard import (
    clear_insert_restriction,
    insert_block_reason,
    is_insert_restriction_error,
    record_insert_restriction,
    record_insert_success,
)
from src.config import Settings, get_blogger_redirect_uri, upsert_env_variables
from src.publishers.base import BasePublisher, PublishRequest, PublishResult
from src.publishers.image_host import PublicImageHost

GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
BLOGGER_API_BASE = "https://www.googleapis.com/blogger/v3"
BLOGGER_OAUTH_SCOPE = "https://www.googleapis.com/auth/blogger"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8000/api/blogger/oauth/callback"

LABEL_TAG_PATTERN = re.compile(r"#([^\s#.,!?;:()\[\]{}\"'`~]+)")


def render_markdown_to_html(md_text: str) -> str:
    """Convert Markdown blog body into clean semantic HTML for Google Blogger."""
    return markdown.markdown(
        (md_text or "").strip(),
        extensions=["extra", "sane_lists", "nl2br"],
    )


def build_blogger_oauth_authorize_url(client_id: str, redirect_uri: str | None = None) -> str:
    """Build 1-click Google OAuth 2.0 consent URL requesting offline refresh_token for Blogger API v3."""
    redirect_uri = redirect_uri or get_blogger_redirect_uri()
    params = {
        "client_id": client_id.strip(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": BLOGGER_OAUTH_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{GOOGLE_OAUTH_AUTH_URL}?{urlencode(params)}"


def exchange_blogger_auth_code(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str | None = None,
    session: requests.Session | None = None,
) -> dict[str, str]:
    """Exchange OAuth authorization code for permanent refresh_token and auto-discover primary Blogger blogId."""
    redirect_uri = redirect_uri or get_blogger_redirect_uri()
    http = session or requests.Session()
    token_resp = http.post(
        GOOGLE_OAUTH_TOKEN_URL,
        data={
            "code": code.strip(),
            "client_id": client_id.strip(),
            "client_secret": client_secret.strip(),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=25,
    )
    if token_resp.status_code >= 400:
        raise RuntimeError(f"Google OAuth token exchange failed ({token_resp.status_code}): {token_resp.text[:250]}")

    token_data = token_resp.json()
    access_token = str(token_data.get("access_token") or "").strip()
    refresh_token = str(token_data.get("refresh_token") or "").strip()
    if not access_token:
        raise RuntimeError("Google OAuth response did not include access_token.")

    blogs_resp = http.get(
        f"{BLOGGER_API_BASE}/users/self/blogs",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=25,
    )
    if blogs_resp.status_code >= 400:
        raise RuntimeError(f"Google Blogger list blogs failed ({blogs_resp.status_code}): {blogs_resp.text[:250]}")

    blogs = blogs_resp.json().get("items") or []
    blog_id = str(blogs[0].get("id") or "") if blogs else ""
    blog_name = str(blogs[0].get("name") or "") if blogs else ""
    blog_url = str(blogs[0].get("url") or "") if blogs else ""

    updates: dict[str, str] = {}
    if refresh_token:
        updates["BLOGGER_REFRESH_TOKEN"] = refresh_token
    if blog_id:
        updates["BLOGGER_BLOG_ID"] = blog_id
    if updates:
        upsert_env_variables(updates)

    return {
        "refresh_token_saved": "true" if refresh_token else "false",
        "blog_id": blog_id,
        "blog_name": blog_name,
        "blog_url": blog_url,
    }


class BlogPublisher(BasePublisher):
    """Publish long-form HTML post with top hero image to Google Blogger via official Blogger API v3."""

    platform_name = "blog"
    provider_name = "google_blogger_v3"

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

    def check_credentials(self) -> tuple[bool, list[str]]:
        missing: list[str] = []
        if not self.settings.blogger_client_id:
            missing.append("BLOGGER_CLIENT_ID")
        if not self.settings.blogger_client_secret:
            missing.append("BLOGGER_CLIENT_SECRET")
        if not self.settings.blogger_refresh_token:
            missing.append("BLOGGER_REFRESH_TOKEN")
        return len(missing) == 0, missing

    def _is_draft_mode(self, requested_status: str) -> bool:
        normalized = (requested_status or self.settings.blogger_default_status or "publish").strip().lower()
        return normalized == "draft"

    def _fetch_access_token(self) -> str:
        resp = self.session.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": self.settings.blogger_client_id,
                "client_secret": self.settings.blogger_client_secret,
                "refresh_token": self.settings.blogger_refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=25,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google Blogger OAuth refresh failed ({resp.status_code}): {resp.text[:240]}")
        token = str(resp.json().get("access_token") or "").strip()
        if not token:
            raise RuntimeError("Google OAuth refresh did not return access_token.")
        return token

    def _resolve_blog_id(self, access_token: str) -> str:
        if self.settings.blogger_blog_id:
            return self.settings.blogger_blog_id
        resp = self.session.get(
            f"{BLOGGER_API_BASE}/users/self/blogs",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=25,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google Blogger blog lookup failed ({resp.status_code}): {resp.text[:240]}")
        items = resp.json().get("items") or []
        if not items:
            raise RuntimeError(
                "연결된 Google 계정에 개설된 Blogger 블로그가 없습니다. https://www.blogger.com 에서 무료 블로그를 1개 먼저 생성해 주세요."
            )
        blog_id = str(items[0]["id"])
        upsert_env_variables({"BLOGGER_BLOG_ID": blog_id})
        return blog_id

    def probe_account_access(self) -> tuple[bool, str]:
        """Verify OAuth refresh and blog admin membership without creating a post."""
        configured, missing = self.check_credentials()
        if not configured:
            return False, f"Google Blogger credentials missing: {', '.join(missing)}"
        try:
            access_token = self._fetch_access_token()
            blog_id = self._resolve_blog_id(access_token)
            membership = self.session.get(
                f"{BLOGGER_API_BASE}/users/self/blogs/{blog_id}",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=25,
            )
            if membership.status_code >= 400:
                return False, f"Google Blogger blog membership lookup failed ({membership.status_code}): {membership.text[:220]}"
            info = (membership.json() or {}).get("blog_user_info") or {}
            if not info.get("hasAdminAccess"):
                return False, "Google Blogger 계정에 이 블로그의 관리자 권한이 없습니다."
            return True, "account_ok"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def probe_write_access(self, *, allow_insert: bool = True) -> tuple[bool, str]:
        """Create and delete a draft post to verify Blogger API write permission."""
        configured, missing = self.check_credentials()
        if not configured:
            return False, f"Google Blogger credentials missing: {', '.join(missing)}"
        blocked = insert_block_reason()
        if blocked:
            account_ok, account_detail = self.probe_account_access()
            if not account_ok:
                return False, account_detail
            return False, blocked
        if not allow_insert:
            return self.probe_account_access()
        try:
            access_token = self._fetch_access_token()
            blog_id = self._resolve_blog_id(access_token)
            post_resp = self.session.post(
                f"{BLOGGER_API_BASE}/blogs/{blog_id}/posts/",
                params={"isDraft": "true"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json={
                    "kind": "blogger#post",
                    "blog": {"id": blog_id},
                    "title": "OmniPost write-health probe",
                    "content": "<p>OmniPost Blogger API write health probe</p>",
                },
                timeout=35,
            )
            if post_resp.status_code >= 400:
                detail = f"Google Blogger write probe failed ({post_resp.status_code}): {post_resp.text[:220]}"
                if post_resp.status_code == 403 and is_insert_restriction_error(detail):
                    record_insert_restriction(detail)
                    return False, insert_block_reason() or detail
                return False, detail
            post_id = str((post_resp.json() or {}).get("id") or "")
            if post_id:
                delete_resp = self.session.delete(
                    f"{BLOGGER_API_BASE}/blogs/{blog_id}/posts/{post_id}",
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=25,
                )
                if delete_resp.status_code >= 400:
                    clear_insert_restriction()
                    return True, "write_ok_delete_skipped"
            clear_insert_restriction()
            return True, "write_ok"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def publish(self, request: PublishRequest) -> PublishResult:
        started = time.perf_counter()
        configured, missing = self.check_credentials()
        is_draft = self._is_draft_mode(request.blog_status)
        mode_label = "draft" if is_draft else "publish"
        diagnostics: dict[str, Any] = {
            "blog_provider": self.provider_name,
            "credentials_configured": configured,
            "missing_keys": missing,
            "effective_status": mode_label,
        }

        try:
            title = (request.title or "").strip()
            body_md = (request.body or "").strip()
            if not title:
                raise ValueError("Google Blogger post title cannot be empty.")
            if not body_md:
                raise ValueError("Google Blogger post body cannot be empty.")

            if not request.dry_run:
                blocked = insert_block_reason()
                if blocked:
                    diagnostics["insert_blocked"] = True
                    raise RuntimeError(blocked)

            html_body = render_markdown_to_html(body_md)
            hero_html = ""
            if request.attach_image and request.image_path:
                host_ok, _ = self.image_host.check_credentials()
                if request.dry_run or host_ok:
                    public_img_url, img_diag = self.image_host.upload_public_jpeg(
                        request.image_path,
                        dry_run=request.dry_run,
                        validate_ig_ratio=False,
                    )
                    diagnostics["hero_image_url"] = public_img_url
                    diagnostics["hero_jpeg_bytes"] = img_diag.get("jpeg_size_bytes", 0)
                    safe_alt = html.escape(title, quote=True)
                    hero_html = (
                        f'<div style="margin:0 0 24px 0;">'
                        f'<img src="{public_img_url}" alt="{safe_alt}" '
                        f'style="width:100%;max-width:860px;height:auto;border-radius:12px;display:block;" />'
                        f"</div>\n"
                    )

            final_html = f"{hero_html}{html_body}"
            diagnostics["markdown_chars"] = len(body_md)
            diagnostics["html_chars"] = len(final_html)

            if request.dry_run:
                elapsed = int((time.perf_counter() - started) * 1000)
                cred_note = "인증 키 설정 완료" if configured else f"미설정 키({', '.join(missing)})"
                return PublishResult(
                    platform=self.platform_name,
                    provider=self.provider_name,
                    success=True,
                    dry_run=True,
                    published_url=f"https://dry-run.blogspot.com/2026/12/{mode_label}-preview.html",
                    post_id="dryrun_blogger_001",
                    message=(
                        f"[Dry-Run 검증 통과] Google Blogger · 모드={mode_label} · "
                        f"HTML 변환({len(final_html)}자) · {cred_note}"
                    ),
                    elapsed_ms=elapsed,
                    diagnostics=diagnostics,
                )

            if not configured:
                raise RuntimeError(f"Google Blogger credentials missing in .env: {', '.join(missing)}")

            blocked = insert_block_reason()
            if blocked:
                raise RuntimeError(blocked)

            access_token = self._fetch_access_token()
            blog_id = self._resolve_blog_id(access_token)
            diagnostics["blog_id"] = blog_id

            labels = [m.group(1)[:40] for m in LABEL_TAG_PATTERN.finditer(body_md)][:8]
            post_payload: dict[str, Any] = {
                "kind": "blogger#post",
                "blog": {"id": blog_id},
                "title": title,
                "content": final_html,
            }
            if labels:
                post_payload["labels"] = labels

            post_resp = self.session.post(
                f"{BLOGGER_API_BASE}/blogs/{blog_id}/posts/",
                params={"isDraft": "true" if is_draft else "false"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json=post_payload,
                timeout=35,
            )
            if post_resp.status_code >= 400:
                detail = f"Google Blogger post creation failed ({post_resp.status_code}): {post_resp.text[:260]}"
                if post_resp.status_code == 403 and is_insert_restriction_error(detail):
                    record_insert_restriction(detail)
                    raise RuntimeError(insert_block_reason() or detail)
                raise RuntimeError(detail)

            created = post_resp.json()
            record_insert_success()
            post_id = str(created.get("id") or "")
            post_url = str(created.get("url") or f"https://www.blogger.com/blog/posts/{blog_id}")

            elapsed = int((time.perf_counter() - started) * 1000)
            return PublishResult(
                platform=self.platform_name,
                provider=self.provider_name,
                success=True,
                dry_run=False,
                published_url=post_url,
                post_id=post_id,
                message=f"Google Blogger 실시간 {mode_label} 발행 완료",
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
                message="Google Blogger 발행 실패",
                elapsed_ms=elapsed,
                diagnostics=diagnostics,
            )
