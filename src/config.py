"""Environment configuration loader, live-verified Gemini model ring, sticky model state, and 3-channel publishing settings."""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
IS_VERCEL = bool(os.getenv("VERCEL"))
RUNTIME_DIR = Path("/tmp/omnipost") if IS_VERCEL else BASE_DIR
ENV_PATH = BASE_DIR / ".env"
OUTPUT_DIR = RUNTIME_DIR / "결과물"
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
ICONS_DIR = BASE_DIR / "icons"
NOTION_STATE_PATH = RUNTIME_DIR / ".notion_state.json"
MODEL_STATE_PATH = RUNTIME_DIR / ".gemini_model_state.json"
BUNDLED_OUTPUT_DIR = BASE_DIR / "결과물"

APP_NAME = "OmniPost"
APP_DESCRIPTION = "AI Multi-Channel Social & Blog Content Generator & Auto-Publisher (Instagram · Google Blogger · Telegra.ph)"
DEFAULT_TOPIC = "2026년 AI 에이전트가 바꾸는 직장인의 하루"

# 7 live-verified working models on this API key, ordered by measured speed and JSON reliability
VERIFIED_TEXT_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-3.1-flash-lite",
    "gemini-helium",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemma-4-31b-it",
)

# Secondary reserve models (valid endpoints that may recover when transient 503 clears)
RESERVE_TEXT_MODELS: tuple[str, ...] = (
    "gemini-3.7-flash",
    "gemini-4-helium",
    "gemini-3.8-flash",
    "gemma-4-26b-a4b-it",
)

_STATE_LOCK = threading.Lock()
KST = timezone(timedelta(hours=9))


def _parse_bool(raw: str | None, default: bool = True) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def normalize_notion_id(raw_value: str) -> str:
    """Extract a clean 32-character hex or UUID Notion page/database ID from a raw ID or Notion URL."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return ""
    cleaned = cleaned.split("?")[0].split("#")[0].rstrip("/")
    match = re.search(r"([0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$", cleaned)
    if match:
        hex_only = match.group(1).replace("-", "").lower()
        return f"{hex_only[0:8]}-{hex_only[8:12]}-{hex_only[12:16]}-{hex_only[16:20]}-{hex_only[20:32]}"
    return cleaned


def upsert_env_variables(updates: dict[str, str], env_path: Path = ENV_PATH) -> None:
    """Safely update or append key=value pairs inside .env while preserving comments and other keys."""
    for key, value in updates.items():
        os.environ[key] = value
    if IS_VERCEL:
        return
    existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    for key, value in updates.items():
        pattern = re.compile(rf"(?m)^{re.escape(key)}=.*$")
        if pattern.search(existing):
            existing = pattern.sub(f"{key}={value}", existing)
        else:
            existing = existing.rstrip() + f"\n{key}={value}\n"
    env_path.write_text(existing, encoding="utf-8")


def ensure_runtime_storage() -> None:
    """Create writable runtime folders and seed bundled deliverables on read-only hosts such as Vercel."""
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if not IS_VERCEL or not BUNDLED_OUTPUT_DIR.exists():
        return
    for item in BUNDLED_OUTPUT_DIR.iterdir():
        dest = OUTPUT_DIR / item.name
        if dest.exists():
            continue
        dest.write_bytes(item.read_bytes())


def _normalize_public_origin(raw: str) -> str:
    """Normalize a host or origin into a scheme-qualified public base URL."""
    value = (raw or "").strip().rstrip("/")
    if not value:
        return ""
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return f"https://{value}"


def get_public_base_url() -> str:
    """Return the public site origin used for OAuth callbacks and absolute links.

    Priority:
      1. PUBLIC_BASE_URL (explicit production pin)
      2. VERCEL_PROJECT_PRODUCTION_URL (stable Vercel production domain)
      3. VERCEL_URL (unique deployment host; last Vercel fallback)
      4. Local studio origin
    """
    explicit = _normalize_public_origin(os.getenv("PUBLIC_BASE_URL", ""))
    if explicit:
        return explicit
    production = _normalize_public_origin(os.getenv("VERCEL_PROJECT_PRODUCTION_URL", ""))
    if production:
        return production
    vercel_url = _normalize_public_origin(os.getenv("VERCEL_URL", ""))
    if vercel_url:
        return vercel_url
    return "http://127.0.0.1:8000"


def get_blogger_redirect_uri() -> str:
    """Resolve Google Blogger OAuth redirect URI for local or Vercel hosting."""
    explicit = os.getenv("BLOGGER_REDIRECT_URI", "").strip()
    if explicit:
        return explicit
    return f"{get_public_base_url()}/api/blogger/oauth/callback"


def load_last_successful_model(state_path: Path = MODEL_STATE_PATH) -> str | None:
    """Read the most recently succeeded text model from local persistent state."""
    with _STATE_LOCK:
        if not state_path.exists():
            return None
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            model = str(data.get("last_successful_text_model", "")).strip()
            return model or None
        except Exception:  # noqa: BLE001
            return None


def save_last_successful_model(model_name: str, state_path: Path = MODEL_STATE_PATH) -> None:
    """Persist the most recently succeeded text model as the new default for all subsequent calls."""
    cleaned = (model_name or "").strip()
    if not cleaned:
        return
    with _STATE_LOCK:
        payload: dict[str, str] = {}
        if state_path.exists():
            try:
                payload = json.loads(state_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                payload = {}
        payload["last_successful_text_model"] = cleaned
        payload["updated_at"] = datetime.now(KST).isoformat(timespec="seconds")
        state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    gemini_api_key: str
    gemini_text_model: str
    gemini_text_fallback_models: tuple[str, ...]
    gemini_image_model: str
    gemini_image_fallback_model: str
    notion_api_key: str
    notion_page_id: str
    notion_version: str
    notion_console_page_id: str = ""

    # Publishing safety switch
    publish_dry_run: bool = True

    # Public HTTPS image hosting (shared across Instagram, Google Blogger, Telegra.ph)
    image_host_provider: str = "imgbb"
    imgbb_api_key: str = ""
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = ""
    gcs_bucket_name: str = ""
    google_application_credentials: str = ""

    # Channel 1: Meta Instagram Graph API
    ig_user_id: str = ""
    ig_access_token: str = ""

    # Channel 2: Google Blogger API v3 (OAuth 2.0 permanent refresh token)
    blogger_client_id: str = ""
    blogger_client_secret: str = ""
    blogger_refresh_token: str = ""
    blogger_blog_id: str = ""
    blogger_default_status: str = "publish"

    # Channel 3: Telegra.ph API (Permanent Instant Briefing Article)
    telegraph_access_token: str = ""
    telegraph_author_name: str = "OmniPost AI Hub"
    unsplash_access_key: str = ""
    unsplash_app_name: str = "OmniPost"

    def build_text_model_ring(self, state_path: Path = MODEL_STATE_PATH) -> list[str]:
        """Build ordered circular failover list starting from the last succeeded model."""
        base_pool: list[str] = []
        for candidate in (
            self.gemini_text_model,
            *self.gemini_text_fallback_models,
            *VERIFIED_TEXT_MODELS,
            *RESERVE_TEXT_MODELS,
        ):
            name = (candidate or "").strip()
            if name and name not in base_pool:
                base_pool.append(name)

        last_ok = load_last_successful_model(state_path=state_path)
        if last_ok:
            if last_ok in base_pool:
                primary_ring = [m for m in base_pool if m not in RESERVE_TEXT_MODELS]
                reserve_ring = [m for m in base_pool if m in RESERVE_TEXT_MODELS]
                if last_ok in primary_ring:
                    p_idx = primary_ring.index(last_ok)
                    return primary_ring[p_idx:] + primary_ring[:p_idx] + reserve_ring
                return [last_ok] + [m for m in base_pool if m != last_ok]
            return [last_ok, *base_pool]
        return base_pool

    def validate_credentials(self) -> list[str]:
        """Return a list of missing or placeholder required core generation environment variable names."""
        missing: list[str] = []
        placeholders = {
            "",
            "your_gemini_api_key_here",
            "your_notion_integration_secret_here",
            "your_target_notion_page_id_here",
        }
        if self.gemini_api_key.strip() in placeholders:
            missing.append("GEMINI_API_KEY")
        if self.notion_api_key.strip() in placeholders:
            missing.append("NOTION_API_KEY")
        if self.notion_page_id.strip() in placeholders:
            missing.append("NOTION_PAGE_ID")
        return missing


def load_settings(override_env: bool = True) -> Settings:
    """Reload .env from disk and return a validated Settings object."""
    load_dotenv(dotenv_path=ENV_PATH, override=override_env)
    raw_fallbacks = os.getenv("GEMINI_TEXT_FALLBACK_MODELS", "").strip()
    if raw_fallbacks:
        parsed_fallbacks = tuple(m.strip() for m in raw_fallbacks.split(",") if m.strip())
    else:
        legacy_single = os.getenv("GEMINI_TEXT_FALLBACK_MODEL", "").strip()
        if legacy_single:
            parsed_fallbacks = (*VERIFIED_TEXT_MODELS, legacy_single)
        else:
            parsed_fallbacks = VERIFIED_TEXT_MODELS

    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_text_model=os.getenv("GEMINI_TEXT_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
        gemini_text_fallback_models=parsed_fallbacks,
        gemini_image_model=os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image").strip() or "gemini-3.1-flash-image",
        gemini_image_fallback_model=os.getenv("GEMINI_IMAGE_FALLBACK_MODEL", "gemini-2.5-flash-image").strip() or "gemini-2.5-flash-image",
        unsplash_access_key=(
            os.getenv("UNSPLASH_ACCESS_KEY", "").strip()
            or os.getenv("UNSPLASH_API_KEY", "").strip()
        ),
        unsplash_app_name=os.getenv("UNSPLASH_APP_NAME", "OmniPost").strip() or "OmniPost",
        notion_api_key=os.getenv("NOTION_API_KEY", "").strip(),
        notion_page_id=normalize_notion_id(os.getenv("NOTION_PAGE_ID", "")),
        notion_version=os.getenv("NOTION_VERSION", "2026-12-01").strip() or "2026-12-01",
        notion_console_page_id=normalize_notion_id(os.getenv("NOTION_CONSOLE_PAGE_ID", "")),
        publish_dry_run=_parse_bool(os.getenv("PUBLISH_DRY_RUN"), default=True),
        image_host_provider=(os.getenv("IMAGE_HOST_PROVIDER", "imgbb").strip().lower() or "imgbb"),
        imgbb_api_key=os.getenv("IMGBB_API_KEY", "").strip(),
        cloudinary_cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME", "").strip(),
        cloudinary_api_key=os.getenv("CLOUDINARY_API_KEY", "").strip(),
        cloudinary_api_secret=os.getenv("CLOUDINARY_API_SECRET", "").strip(),
        gcs_bucket_name=os.getenv("GCS_BUCKET_NAME", "").strip(),
        google_application_credentials=os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip(),
        ig_user_id=os.getenv("IG_USER_ID", "").strip(),
        ig_access_token=os.getenv("IG_ACCESS_TOKEN", "").strip(),
        blogger_client_id=os.getenv("BLOGGER_CLIENT_ID", "").strip(),
        blogger_client_secret=os.getenv("BLOGGER_CLIENT_SECRET", "").strip(),
        blogger_refresh_token=os.getenv("BLOGGER_REFRESH_TOKEN", "").strip(),
        blogger_blog_id=os.getenv("BLOGGER_BLOG_ID", "").strip(),
        blogger_default_status=(os.getenv("BLOGGER_DEFAULT_STATUS", "publish").strip().lower() or "publish"),
        telegraph_access_token=os.getenv("TELEGRAPH_ACCESS_TOKEN", "").strip(),
        telegraph_author_name=(os.getenv("TELEGRAPH_AUTHOR_NAME", "OmniPost AI Hub").strip() or "OmniPost AI Hub"),
    )
