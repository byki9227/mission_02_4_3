"""Topic-matched photo fallbacks used when Gemini image generation is unavailable."""

from __future__ import annotations

import io
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import requests
from PIL import Image, ImageDraw, ImageFont

from src.unsplash_quota import (
    can_fetch_unsplash_photo,
    record_unsplash_photo,
    reserve_unsplash_api_request,
    unsplash_quota_snapshot,
)

logger = logging.getLogger(__name__)

PHOTO_USER_AGENT = "OmniPost/1.0 (https://omnipost-wheat.vercel.app; educational content publisher)"
HERO_SIZE = (1600, 900)
SAFE_OPENVERSE_LICENSES = "cc0,pdm,by,by-sa"
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024


@dataclass
class FallbackPhoto:
    """Downloaded topic photo cropped to a 16:9 hero PNG."""

    png_bytes: bytes
    source: str
    query: str
    attribution: str
    photo_id: str = ""


def crop_to_hero_png(raw_bytes: bytes, size: tuple[int, int] = HERO_SIZE) -> bytes:
    """Center-crop any photo to 16:9 and export a 1600x900 RGB PNG."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        width, height = rgb.size
        target_ratio = size[0] / size[1]
        current_ratio = width / max(height, 1)
        if current_ratio > target_ratio:
            new_w = int(height * target_ratio)
            left = max(0, (width - new_w) // 2)
            rgb = rgb.crop((left, 0, left + new_w, height))
        elif current_ratio < target_ratio:
            new_h = int(width / target_ratio)
            top = max(0, (height - new_h) // 2)
            rgb = rgb.crop((0, top, width, top + new_h))
        rgb = rgb.resize(size, Image.Resampling.LANCZOS)
        out = io.BytesIO()
        rgb.save(out, format="PNG", optimize=True)
        return out.getvalue()


def overlay_photo_credit(png_bytes: bytes, credit: str) -> bytes:
    """Draw a discreet photo credit so published Unsplash/Openverse images stay attributable."""
    clean = re.sub(r"\s+", " ", (credit or "").strip())
    if not clean:
        return png_bytes
    with Image.open(io.BytesIO(png_bytes)) as img:
        canvas = img.convert("RGBA")
        overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        font = _load_credit_font(18)
        text = clean[:90]
        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        pad_x, pad_y = 14, 8
        x2 = canvas.size[0] - 18
        y2 = canvas.size[1] - 16
        x1 = max(18, x2 - text_w - pad_x * 2)
        y1 = max(16, y2 - text_h - pad_y * 2)
        draw.rounded_rectangle((x1, y1, x2, y2), radius=10, fill=(8, 12, 24, 150))
        draw.text((x1 + pad_x, y1 + pad_y - 1), text, font=font, fill=(255, 255, 255, 230))
        composed = Image.alpha_composite(canvas, overlay).convert("RGB")
        out = io.BytesIO()
        composed.save(out, format="PNG", optimize=True)
        return out.getvalue()


def build_photo_search_query(topic: str, visual_prompt: str = "") -> str:
    """Build a short English photo-search query from the visual prompt or Korean topic."""
    latin = re.findall(r"[A-Za-z][A-Za-z\-]{2,}", visual_prompt or "")
    stop = {
        "the", "and", "with", "from", "that", "this", "into", "over", "under", "for",
        "cinematic", "editorial", "illustration", "photography", "widescreen", "framing",
        "balanced", "negative", "space", "warm", "natural", "morning", "sunlight",
        "subtle", "futuristic", "holographic", "accents", "modern", "scene", "clean",
        "focal", "point", "zero", "text", "letters", "numbers", "watermarks", "logos",
        "must", "there", "image", "prompt", "beside", "studies", "study",
    }
    keywords: list[str] = []
    for word in latin:
        lowered = word.lower()
        if lowered in stop or lowered in keywords:
            continue
        keywords.append(lowered)
        if len(keywords) >= 8:
            break
    topic_query = _topic_photo_query(topic)
    if keywords:
        mixed = []
        for word in [*topic_query.split(), *keywords]:
            if word not in mixed:
                mixed.append(word)
            if len(mixed) >= 6:
                break
        return " ".join(mixed)
    return topic_query


def _topic_photo_query(topic: str) -> str:
    topic_map = (
        (("ai", "인공지능", "리터러시"), "business professional laptop office"),
        (("중산층", "경제"), "asian city professionals commuting"),
        (("직장", "업무", "오피스"), "modern office worker laptop"),
        (("서울", "한국", "동북아"), "seoul city professional lifestyle"),
    )
    lowered_topic = (topic or "").lower()
    for needles, query in topic_map:
        if any(needle in lowered_topic for needle in needles):
            return query
    return "modern editorial technology lifestyle"


def photo_query_candidates(topic: str, visual_prompt: str = "") -> list[str]:
    """Return progressively broader photo queries so a miss still yields a real image."""
    primary = build_photo_search_query(topic, visual_prompt)
    candidates = [
        primary,
        _topic_photo_query(topic),
        "office worker laptop",
    ]
    unique: list[str] = []
    for item in candidates:
        cleaned = re.sub(r"\s+", " ", item).strip()
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return unique


def fetch_topic_photo(
    *,
    topic: str,
    visual_prompt: str = "",
    unsplash_access_key: str = "",
    unsplash_app_name: str = "OmniPost",
    session: requests.Session | None = None,
) -> FallbackPhoto:
    """Fetch a fresh topic-matched photo from Unsplash, Wikimedia, then Openverse."""
    queries = photo_query_candidates(topic, visual_prompt)
    http = session or requests.Session()
    errors: list[str] = []

    if unsplash_access_key:
        if not can_fetch_unsplash_photo():
            snap = unsplash_quota_snapshot()
            logger.warning(
                "Skipping Unsplash to stay under the free hourly limit "
                "(photos %s/%s, api requests %s/%s)",
                snap["photos_used"],
                snap["max_photos_per_hour"],
                snap["api_requests_used"],
                snap["max_api_requests_per_hour"],
            )
        else:
            # One search is enough: Unsplash returns up to 12 photos per request.
            query = queries[0]
            try:
                photo = _fetch_unsplash_photo(http, query, unsplash_access_key, unsplash_app_name)
                if photo:
                    return photo
            except Exception as exc:  # noqa: BLE001
                errors.append(f"unsplash:{query}: {exc}")
                logger.warning("Unsplash fallback failed for '%s': %s", query, exc)

    for query in queries:
        try:
            photo = _fetch_wikimedia_photo(http, query)
            if photo:
                return photo
        except Exception as exc:  # noqa: BLE001
            errors.append(f"wikimedia:{query}: {exc}")
            logger.warning("Wikimedia fallback failed for '%s': %s", query, exc)

    for query in queries[:2]:
        try:
            photo = _fetch_openverse_photo(http, query)
            if photo:
                return photo
        except Exception as exc:  # noqa: BLE001
            errors.append(f"openverse:{query}: {exc}")
            logger.warning("Openverse fallback failed for '%s': %s", query, exc)

    raise RuntimeError("No topic photo fallback succeeded. " + " | ".join(errors))


def _fetch_unsplash_photo(
    http: requests.Session,
    query: str,
    access_key: str,
    app_name: str,
) -> FallbackPhoto | None:
    headers = {
        "Authorization": f"Client-ID {access_key}",
        "Accept-Version": "v1",
        "User-Agent": PHOTO_USER_AGENT,
    }
    params = {
        "query": query,
        "orientation": "landscape",
        "per_page": 12,
        "content_filter": "high",
        "page": 1,
    }
    resp = _unsplash_api_get(http, "https://api.unsplash.com/search/photos", headers=headers, params=params)
    results = list((resp.json() or {}).get("results") or [])
    random.shuffle(results)
    for item in results:
        urls = item.get("urls") or {}
        download_url = urls.get("regular") or urls.get("full") or urls.get("raw")
        if not download_url:
            continue
        raw = _download_image_bytes(http, download_url)
        if not raw:
            continue
        _trigger_unsplash_download(http, item, access_key)
        record_unsplash_photo()
        user = item.get("user") or {}
        photographer = str(user.get("name") or "Unsplash photographer").strip()
        username = str(user.get("username") or "").strip()
        utm = urlencode({"utm_source": app_name or "OmniPost", "utm_medium": "referral"})
        profile = f"https://unsplash.com/@{username}?{utm}" if username else f"https://unsplash.com/?{utm}"
        attribution = f"Photo: {photographer} / Unsplash ({profile})"
        png = overlay_photo_credit(crop_to_hero_png(raw), f"Photo: {photographer} / Unsplash")
        return FallbackPhoto(
            png_bytes=png,
            source="unsplash",
            query=query,
            attribution=attribution,
            photo_id=str(item.get("id") or ""),
        )
    return None


def _fetch_wikimedia_photo(http: requests.Session, query: str) -> FallbackPhoto | None:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrlimit": 12,
        "gsrnamespace": 6,
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": 1600,
    }
    payload = _wikimedia_query(http, params)
    pages = list(((payload.get("query") or {}).get("pages") or {}).values())
    if not pages:
        pages = _wikimedia_category_pages(http, query)
    random.shuffle(pages)
    blocked = ("handcuff", "prison", "crime", "sleep", "asleep", "nude", "blood", "weapon", "botox", "dark", "clutter")
    for page in pages:
        title = str(page.get("title") or "")
        if any(bad in title.lower() for bad in blocked):
            continue
        info = ((page.get("imageinfo") or [{}])[0]) or {}
        mime = str(info.get("mime") or "")
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        if not mime.startswith("image/") or mime.endswith("svg+xml"):
            continue
        if width and width < 1200:
            continue
        download_url = str(info.get("thumburl") or info.get("url") or "").strip()
        raw = _download_image_bytes(http, download_url) if download_url else b""
        if not raw:
            continue
        meta = info.get("extmetadata") or {}
        artist = _strip_html(_meta_value(meta, "Artist") or "Wikimedia Commons")
        license_name = _meta_value(meta, "LicenseShortName")
        landing = str(info.get("descriptionurl") or "").strip()
        attribution = f"Photo: {artist} / Wikimedia Commons ({license_name}) {landing}".strip()
        png = overlay_photo_credit(crop_to_hero_png(raw), f"Photo: {artist[:40]} / Wikimedia")
        photo = FallbackPhoto(
            png_bytes=png,
            source="wikimedia",
            query=query,
            attribution=attribution,
            photo_id=title,
        )
        if not height or width >= height:
            return photo
        portrait_fallback = photo
    return portrait_fallback if "portrait_fallback" in locals() else None


def _wikimedia_query(http: requests.Session, params: dict[str, Any]) -> dict[str, Any]:
    last_error = "unknown"
    for attempt in range(1, 4):
        resp = _get_with_retry(
            http,
            "https://commons.wikimedia.org/w/api.php",
            params=params,
            headers={"User-Agent": PHOTO_USER_AGENT},
        )
        payload = resp.json() or {}
        error = payload.get("error") or {}
        if not error:
            return payload
        last_error = str(error.get("info") or error)
        time.sleep(1.5 * attempt)
    logger.warning("Wikimedia query failed: %s", last_error)
    return {}


def _wikimedia_category_pages(http: requests.Session, query: str) -> list[dict[str, Any]]:
    category = "Category:People using laptops"
    lowered = query.lower()
    if "seoul" in lowered or "city" in lowered:
        category = "Category:Seoul"
    elif "office" in lowered:
        category = "Category:Offices"
    payload = _wikimedia_query(
        http,
        {
            "action": "query",
            "format": "json",
            "generator": "categorymembers",
            "gcmtitle": category,
            "gcmtype": "file",
            "gcmlimit": 20,
            "prop": "imageinfo",
            "iiprop": "url|mime|size|extmetadata",
            "iiurlwidth": 1600,
        },
    )
    return list(((payload.get("query") or {}).get("pages") or {}).values())


def _meta_value(meta: dict[str, Any], key: str) -> str:
    raw = meta.get(key)
    if isinstance(raw, dict):
        return str(raw.get("value") or "").strip()
    return str(raw or "").strip()


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", text).strip() or "Wikimedia Commons"


def _fetch_openverse_photo(http: requests.Session, query: str) -> FallbackPhoto | None:
    params = {
        "q": query,
        "license": SAFE_OPENVERSE_LICENSES,
        "aspect_ratio": "wide",
        "size": "large",
        "category": "photograph",
        "page_size": 20,
        "page": 1,
    }
    resp = _get_with_retry(
        http,
        "https://api.openverse.org/v1/images/",
        params=params,
        headers={"User-Agent": PHOTO_USER_AGENT},
    )
    results = list((resp.json() or {}).get("results") or [])
    random.shuffle(results)
    for item in results:
        download_url = str(item.get("url") or "").strip()
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
        title = str(item.get("title") or "").lower()
        if not download_url or (width and width < 1200):
            continue
        if height and width and height > width:
            continue
        if any(bad in title for bad in ("sleep", "asleep", "baby", "nude", "blood", "weapon")):
            continue
        raw = _download_image_bytes(http, download_url)
        if not raw:
            continue
        creator = str(item.get("creator") or "Unknown creator").strip()
        source = str(item.get("source") or "Openverse").strip()
        license_name = str(item.get("license") or "").strip()
        landing = str(item.get("foreign_landing_url") or item.get("url") or "").strip()
        attribution = f"Photo: {creator} / {source} ({license_name}) {landing}".strip()
        png = overlay_photo_credit(crop_to_hero_png(raw), f"Photo: {creator} / {source}")
        return FallbackPhoto(
            png_bytes=png,
            source="openverse",
            query=query,
            attribution=attribution,
            photo_id=str(item.get("id") or ""),
        )
    return None


def _unsplash_api_get(
    http: requests.Session,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
) -> requests.Response:
    """Call api.unsplash.com once, after reserving hourly quota. Image CDN downloads are not counted."""
    if not reserve_unsplash_api_request():
        raise RuntimeError("Unsplash hourly API request cap reached")
    resp = http.get(url, headers=headers, params=params, timeout=25)
    resp.raise_for_status()
    return resp


def _trigger_unsplash_download(http: requests.Session, item: dict[str, Any], access_key: str) -> None:
    location = str(((item.get("links") or {}).get("download_location") or "")).strip()
    if not location:
        return
    try:
        _unsplash_api_get(
            http,
            location,
            headers={"Authorization": f"Client-ID {access_key}", "User-Agent": PHOTO_USER_AGENT},
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Unsplash download tracking skipped: %s", exc)


def _get_with_retry(
    http: requests.Session,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    attempts: int = 3,
) -> requests.Response:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            resp = http.get(url, headers=headers, params=params, timeout=25)
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After") or ""
                wait_s = int(retry_after) if retry_after.isdigit() else 0
                if wait_s > 20 or attempt >= attempts:
                    resp.raise_for_status()
                time.sleep(min(8 * attempt, 12))
                continue
            resp.raise_for_status()
            return resp
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt >= attempts:
                break
            time.sleep(1.2 * attempt)
    raise RuntimeError(f"GET {url} failed: {last_error}") from last_error


def _download_image_bytes(http: requests.Session, url: str) -> bytes:
    resp = http.get(url, headers={"User-Agent": PHOTO_USER_AGENT}, timeout=30)
    resp.raise_for_status()
    data = resp.content or b""
    if len(data) < 2048 or len(data) > MAX_DOWNLOAD_BYTES:
        return b""
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except Exception:  # noqa: BLE001
        return b""
    return data


def _load_credit_font(size: int) -> ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/malgun.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(candidate, size=size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()
