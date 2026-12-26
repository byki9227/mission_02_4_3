"""Google Gemini text/image generation, 3-channel constraint validation (Instagram, Google Blogger, Telegra.ph), and auto-repair."""

from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
from PIL import Image, ImageDraw, ImageFilter

from src.config import (
    MODEL_STATE_PATH,
    RESERVE_TEXT_MODELS,
    Settings,
    save_last_successful_model,
)
from src.photo_fallback import fetch_topic_photo
from src.prompts import (
    TONE_PROFILES,
    ToneMode,
    build_blog_repair_prompt,
    build_instagram_repair_prompt,
    build_telegraph_shorten_prompt,
    build_v1_draft_prompt,
    build_v2_revised_prompt,
    build_v3_final_prompt,
    build_visual_prompt_generator_instruction,
)

logger = logging.getLogger(__name__)

HASHTAG_PATTERN = re.compile(r"#[^\s#.,!?;:()\[\]{}\"'`~]+")
H2_SUBHEADING_PATTERN = re.compile(r"(?m)^##\s+\S+")


@dataclass
class ValidationMetrics:
    """Quantitative validation metrics for a single platform post."""

    passed: bool
    char_count_with_spaces: int
    char_count_without_spaces: int
    hashtag_count: int = 0
    subheading_count: int = 0
    has_line_breaks: bool = False
    repair_attempts: int = 0
    violations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class InstagramPost:
    """Structured Instagram content and validation metrics."""

    caption: str
    hashtags: list[str]
    metrics: ValidationMetrics

    @property
    def full_text(self) -> str:
        hashtag_line = " ".join(self.hashtags)
        return f"{self.caption.strip()}\n\n{hashtag_line}".strip()


@dataclass
class BlogPost:
    """Structured Google Blogger content and validation metrics."""

    title: str
    body: str
    metrics: ValidationMetrics

    @property
    def full_text(self) -> str:
        return f"# {self.title.strip()}\n\n{self.body.strip()}".strip()


@dataclass
class TelegraphPost:
    """Structured Telegra.ph <=280-char micro-briefing content and validation metrics."""

    title: str
    text: str
    metrics: ValidationMetrics

    @property
    def full_text(self) -> str:
        return self.text.strip()


@dataclass
class PlatformBundle:
    """Complete 3-channel content set (Instagram, Google Blogger, Telegra.ph) for a single tone version."""

    topic: str
    tone: ToneMode
    tone_code: str
    tone_label: str
    model_used: str
    instagram: InstagramPost
    blog: BlogPost
    telegraph: TelegraphPost


@dataclass
class GeneratedImageResult:
    """Generated hero image bytes, visual prompt, and metadata."""

    png_bytes: bytes
    notion_png_bytes: bytes
    visual_prompt: str
    model_used: str
    width: int
    height: int
    attribution: str = ""


def extract_hashtags(text: str) -> list[str]:
    """Extract all valid hashtags from text while preserving order."""
    if not text:
        return []
    return HASHTAG_PATTERN.findall(text)


def normalize_hashtags(raw_tags: list[str] | str) -> list[str]:
    """Normalize hashtag list so every item begins with '#' and contains no whitespace or duplicates."""
    if isinstance(raw_tags, str):
        candidates = extract_hashtags(raw_tags)
        if not candidates:
            candidates = [part.strip() for part in re.split(r"[\s,]+", raw_tags) if part.strip()]
    else:
        candidates = []
        for item in raw_tags:
            item_str = str(item).strip()
            if not item_str:
                continue
            if item_str.count("#") > 1:
                candidates.extend(extract_hashtags(item_str))
            else:
                cleaned = re.sub(r"[\s,]+", "", item_str.lstrip("#"))
                if cleaned:
                    candidates.append(f"#{cleaned}")

    seen: set[str] = set()
    unique_tags: list[str] = []
    for tag in candidates:
        normalized = tag if tag.startswith("#") else f"#{tag}"
        normalized = re.sub(r"\s+", "", normalized)
        if len(normalized) <= 1:
            continue
        lowered = normalized.lower()
        if lowered not in seen:
            seen.add(lowered)
            unique_tags.append(normalized)
    return unique_tags


def count_non_space_chars(text: str) -> int:
    """Count characters excluding all whitespace."""
    return len("".join((text or "").split()))


def count_h2_subheadings(markdown_text: str) -> int:
    """Count Markdown H2 ('## ') subheadings at the start of lines."""
    return len(H2_SUBHEADING_PATTERN.findall(markdown_text or ""))


def validate_instagram_content(caption: str, hashtags: list[str]) -> ValidationMetrics:
    """Validate Instagram caption (200-350 chars with spaces, line breaks, 8-12 hashtags)."""
    clean_caption = (caption or "").strip()
    clean_tags = normalize_hashtags(hashtags)
    char_with_spaces = len(clean_caption)
    char_without_spaces = count_non_space_chars(clean_caption)
    has_breaks = "\n" in clean_caption
    violations: list[str] = []

    if char_with_spaces < 200:
        violations.append(f"Instagram caption too short ({char_with_spaces} chars < 200)")
    elif char_with_spaces > 350:
        violations.append(f"Instagram caption too long ({char_with_spaces} chars > 350)")

    if not (8 <= len(clean_tags) <= 12):
        violations.append(f"Instagram hashtag count out of range ({len(clean_tags)} not in 8..12)")

    if not has_breaks:
        violations.append("Instagram caption missing line breaks for readability")

    return ValidationMetrics(
        passed=len(violations) == 0,
        char_count_with_spaces=char_with_spaces,
        char_count_without_spaces=char_without_spaces,
        hashtag_count=len(clean_tags),
        subheading_count=0,
        has_line_breaks=has_breaks,
        violations=violations,
    )


def validate_blog_content(title: str, body: str) -> ValidationMetrics:
    """Validate Google Blogger post (non-empty title, >=500 non-space chars, >=3 '## ' subheadings)."""
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    char_with_spaces = len(clean_body)
    char_without_spaces = count_non_space_chars(clean_body)
    subheadings = count_h2_subheadings(clean_body)
    violations: list[str] = []

    if not clean_title:
        violations.append("Blog title is empty")
    if char_without_spaces < 500:
        violations.append(f"Blog body non-space length too short ({char_without_spaces} chars < 500)")
    if subheadings < 3:
        violations.append(f"Blog body has fewer than 3 H2 ('##') subheadings ({subheadings})")

    return ValidationMetrics(
        passed=len(violations) == 0,
        char_count_with_spaces=char_with_spaces,
        char_count_without_spaces=char_without_spaces,
        hashtag_count=len(extract_hashtags(clean_body)),
        subheading_count=subheadings,
        has_line_breaks="\n" in clean_body,
        violations=violations,
    )


def validate_telegraph_content(text: str) -> ValidationMetrics:
    """Validate Telegra.ph micro-briefing (<=280 chars WITH spaces/hashtags, 2-3 hashtags)."""
    clean_text = (text or "").strip()
    char_with_spaces = len(clean_text)
    char_without_spaces = count_non_space_chars(clean_text)
    tags = extract_hashtags(clean_text)
    violations: list[str] = []

    if char_with_spaces == 0:
        violations.append("Telegra.ph briefing is empty")
    elif char_with_spaces > 280:
        violations.append(f"Telegra.ph briefing exceeds 280 characters ({char_with_spaces} chars > 280)")

    if not (2 <= len(tags) <= 3):
        violations.append(f"Telegra.ph briefing hashtag count out of range ({len(tags)} not in 2..3)")

    return ValidationMetrics(
        passed=len(violations) == 0,
        char_count_with_spaces=char_with_spaces,
        char_count_without_spaces=char_without_spaces,
        hashtag_count=len(tags),
        subheading_count=0,
        has_line_breaks="\n" in clean_text,
        violations=violations,
    )


def parse_json_payload(raw_text: str) -> dict[str, Any]:
    """Safely parse JSON object from Gemini response text, stripping optional markdown fences."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def optimize_png_bytes(raw_image_bytes: bytes, max_bytes: int = 4 * 1024 * 1024) -> tuple[bytes, bytes, int, int]:
    """Return (high_res_png_bytes, notion_safe_png_bytes_under_4mb, width, height)."""
    with Image.open(io.BytesIO(raw_image_bytes)) as img:
        rgb_img = img.convert("RGB")
        width, height = rgb_img.size

        full_buf = io.BytesIO()
        rgb_img.save(full_buf, format="PNG", optimize=True)
        high_res_png = full_buf.getvalue()

        if len(high_res_png) <= max_bytes:
            return high_res_png, high_res_png, width, height

        working = rgb_img
        for scale in (0.85, 0.72, 0.6, 0.5):
            new_w = max(640, int(width * scale))
            new_h = max(360, int(height * scale))
            resized = working.resize((new_w, new_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
            if len(data) <= max_bytes:
                return high_res_png, data, width, height

        quantized = working.resize((1280, 720), Image.Resampling.LANCZOS).quantize(colors=256)
        q_buf = io.BytesIO()
        quantized.save(q_buf, format="PNG", optimize=True)
        return high_res_png, q_buf.getvalue(), width, height


def enforce_telegraph_hard_limit(text: str, topic: str) -> str:
    """Last-resort deterministic guard ensuring Telegra.ph briefing is <=280 chars with 2-3 hashtags."""
    cleaned = (text or "").strip()
    tags = normalize_hashtags(extract_hashtags(cleaned))
    body_without_tags = HASHTAG_PATTERN.sub("", cleaned).strip()
    body_without_tags = re.sub(r"[ \t]{2,}", " ", body_without_tags).strip()

    if len(tags) < 2:
        default_tags = ["#AI에이전트", "#인사이트브리핑", "#업무혁신"]
        for candidate in default_tags:
            if candidate.lower() not in {t.lower() for t in tags}:
                tags.append(candidate)
            if len(tags) >= 2:
                break
    elif len(tags) > 3:
        tags = tags[:3]

    tag_suffix = " " + " ".join(tags)
    allowed_body_len = 280 - len(tag_suffix)
    if len(body_without_tags) > allowed_body_len:
        truncated = body_without_tags[: max(20, allowed_body_len - 1)].rstrip()
        last_punct = max(truncated.rfind("."), truncated.rfind("!"), truncated.rfind("다."))
        if last_punct >= int(allowed_body_len * 0.65):
            body_without_tags = truncated[: last_punct + 1].strip()
        else:
            body_without_tags = truncated.rstrip(" ,·") + "…"
    if not body_without_tags:
        body_without_tags = f"{topic}: 핵심 요약 브리핑."
    return f"{body_without_tags}{tag_suffix}".strip()


class GeminiContentService:
    """Wrapper around official google-genai SDK with 7-model sticky sequential failover and validation."""

    def __init__(self, settings: Settings, model_state_path: Path = MODEL_STATE_PATH) -> None:
        self.settings = settings
        self.model_state_path = model_state_path
        self._lock = threading.Lock()
        self.client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(
                timeout=25000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.image_client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(
                timeout=90000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        initial_ring = settings.build_text_model_ring(state_path=self.model_state_path)
        self._sticky_text_model: str | None = initial_ring[0] if initial_ring else settings.gemini_text_model
        self._sticky_image_model: str | None = None

    def _text_model_candidates(self) -> list[str]:
        ring = self.settings.build_text_model_ring(state_path=self.model_state_path)
        with self._lock:
            sticky = self._sticky_text_model
        if not sticky:
            return ring
        primary = [m for m in ring if m not in RESERVE_TEXT_MODELS]
        reserve = [m for m in ring if m in RESERVE_TEXT_MODELS]
        if sticky in primary:
            idx = primary.index(sticky)
            return primary[idx:] + primary[:idx] + reserve
        if sticky in ring:
            return [sticky] + [m for m in ring if m != sticky]
        return [sticky, *ring]

    def _promote_text_model(self, model_name: str) -> None:
        with self._lock:
            self._sticky_text_model = model_name
        save_last_successful_model(model_name, state_path=self.model_state_path)

    def _image_model_candidates(self) -> list[str]:
        candidates = [
            self._sticky_image_model,
            self.settings.gemini_image_model,
            self.settings.gemini_image_fallback_model,
            "gemini-nano-banana-3",
            "gemini-nano-banana-2.1",
            "gemini-3.1-flash-lite-image",
            "gemini-3-pro-image",
        ]
        deduped: list[str] = []
        for model in candidates:
            if model and model not in deduped:
                deduped.append(model)
        return deduped

    def generate_text_raw(
        self,
        prompt: str,
        json_mode: bool = False,
        temperature: float = 0.7,
    ) -> tuple[str, str]:
        """Call Gemini text model starting from last-succeeded default, failing over immediately in sequence."""
        last_error: Exception | None = None
        candidates = self._text_model_candidates()

        for sweep in (1, 2):
            if sweep == 2:
                logger.warning("Pass 1 exhausted all %d models; running emergency Pass 2 after 1.5s...", len(candidates))
                time.sleep(1.5)

            for idx, model_name in enumerate(candidates):
                try:
                    use_json_mime = json_mode and not model_name.startswith("gemma-")
                    effective_prompt = (
                        f"{prompt}\n\nIMPORTANT: Output raw valid JSON only without markdown fences."
                        if (json_mode and not use_json_mime)
                        else prompt
                    )
                    config_kwargs: dict[str, Any] = {"temperature": temperature}
                    if use_json_mime:
                        config_kwargs["response_mime_type"] = "application/json"

                    response = self.client.models.generate_content(
                        model=model_name,
                        contents=effective_prompt,
                        config=types.GenerateContentConfig(**config_kwargs),
                    )
                    text_out = (response.text or "").strip()
                    if not text_out:
                        raise RuntimeError(f"Empty text response from model {model_name}")

                    self._promote_text_model(model_name)
                    if idx > 0 or sweep > 1:
                        logger.info(
                            "Failover succeeded on %s (promoted as new default primary model)",
                            model_name,
                        )
                    return text_out, model_name
                except Exception as exc:  # noqa: BLE001
                    next_model = candidates[idx + 1] if idx + 1 < len(candidates) else "(end-of-pass)"
                    logger.warning(
                        "[Instant Failover %d/%d] %s failed (%s) -> switching immediately to %s",
                        idx + 1,
                        len(candidates),
                        model_name,
                        str(exc).splitlines()[0][:140],
                        next_model,
                    )
                    last_error = exc

        raise RuntimeError(f"All {len(candidates)} Gemini text models failed across 2 sweeps. Last error: {last_error}") from last_error

    def generate_platform_bundle(
        self,
        topic: str,
        tone: ToneMode = "default",
        user_notes: str = "",
    ) -> PlatformBundle:
        """Generate and strictly validate Instagram, Google Blogger, and Telegra.ph posts for a single tone."""
        prompt = build_v3_final_prompt(topic=topic, tone=tone, user_notes=user_notes)
        raw_json_str, model_used = self.generate_text_raw(prompt=prompt, json_mode=True, temperature=0.7)
        payload = parse_json_payload(raw_json_str)

        # 1. Instagram
        ig_data = payload.get("instagram", {})
        ig_caption = str(ig_data.get("caption", "")).strip()
        ig_tags = normalize_hashtags(ig_data.get("hashtags", []))
        if not ig_tags:
            ig_tags = normalize_hashtags(extract_hashtags(ig_caption))
        ig_caption_clean = self._strip_trailing_hashtag_lines(ig_caption)
        if "\n" not in ig_caption_clean and len(ig_caption_clean) >= 120:
            sentences = re.split(r"(?<=[.!?])\s+", ig_caption_clean)
            if len(sentences) > 1:
                ig_caption_clean = "\n\n".join(s for s in sentences if s)

        ig_metrics = validate_instagram_content(ig_caption_clean, ig_tags)
        ig_attempts = 0
        while not ig_metrics.passed and ig_attempts < 2:
            ig_attempts += 1
            repair_prompt = build_instagram_repair_prompt(topic, ig_caption_clean, ig_tags, tone=tone)
            repaired_str, _ = self.generate_text_raw(repair_prompt, json_mode=True, temperature=0.5)
            repaired_obj = parse_json_payload(repaired_str)
            ig_caption_clean = self._strip_trailing_hashtag_lines(str(repaired_obj.get("caption", ig_caption_clean)).strip())
            ig_tags = normalize_hashtags(repaired_obj.get("hashtags", ig_tags))
            ig_metrics = validate_instagram_content(ig_caption_clean, ig_tags)
        ig_caption_clean, ig_tags = self._finalize_instagram_guard(ig_caption_clean, ig_tags, topic)
        ig_metrics = validate_instagram_content(ig_caption_clean, ig_tags)
        ig_metrics.repair_attempts = ig_attempts

        # 2. Google Blogger
        blog_data = payload.get("blog", {})
        blog_title = str(blog_data.get("title", "")).lstrip("#").strip()
        blog_body = str(blog_data.get("body", "")).strip()
        blog_metrics = validate_blog_content(blog_title, blog_body)
        blog_attempts = 0
        while not blog_metrics.passed and blog_attempts < 2:
            blog_attempts += 1
            repair_prompt = build_blog_repair_prompt(topic, blog_title, blog_body, tone=tone)
            repaired_str, _ = self.generate_text_raw(repair_prompt, json_mode=True, temperature=0.6)
            repaired_obj = parse_json_payload(repaired_str)
            blog_title = str(repaired_obj.get("title", blog_title)).lstrip("#").strip()
            blog_body = str(repaired_obj.get("body", blog_body)).strip()
            blog_metrics = validate_blog_content(blog_title, blog_body)
        blog_metrics.repair_attempts = blog_attempts

        # 3. Telegra.ph Instant Briefing (<=280 chars)
        tg_data = payload.get("telegraph") or payload.get("x_twitter") or {}
        tg_title = str(tg_data.get("title") or f"{topic} — 핵심 브리핑").lstrip("#").strip()
        tg_text = str(tg_data.get("text", "")).strip()
        tg_metrics = validate_telegraph_content(tg_text)
        tg_attempts = 0
        while not tg_metrics.passed and tg_attempts < 2:
            tg_attempts += 1
            shorten_prompt = build_telegraph_shorten_prompt(topic, tg_text, len(tg_text), tone=tone)
            shortened_str, _ = self.generate_text_raw(shorten_prompt, json_mode=True, temperature=0.4)
            shortened_obj = parse_json_payload(shortened_str)
            tg_text = str(shortened_obj.get("text", tg_text)).strip()
            tg_metrics = validate_telegraph_content(tg_text)
        if not tg_metrics.passed:
            tg_text = enforce_telegraph_hard_limit(tg_text, topic=topic)
            tg_metrics = validate_telegraph_content(tg_text)
        tg_metrics.repair_attempts = tg_attempts

        profile = TONE_PROFILES[tone]
        return PlatformBundle(
            topic=topic,
            tone=tone,
            tone_code=profile["code"],
            tone_label=profile["label"],
            model_used=model_used,
            instagram=InstagramPost(caption=ig_caption_clean, hashtags=ig_tags, metrics=ig_metrics),
            blog=BlogPost(title=blog_title, body=blog_body, metrics=blog_metrics),
            telegraph=TelegraphPost(title=tg_title, text=tg_text, metrics=tg_metrics),
        )

    def generate_ab_bundles_parallel(self, topic: str) -> tuple[PlatformBundle, PlatformBundle]:
        """Generate Version A (friendly) and Version B (professional) concurrently."""
        with ThreadPoolExecutor(max_workers=2) as executor:
            future_a = executor.submit(self.generate_platform_bundle, topic, "friendly_a")
            future_b = executor.submit(self.generate_platform_bundle, topic, "professional_b")
            return future_a.result(), future_b.result()

    def generate_hero_image(self, topic: str, user_notes: str = "") -> GeneratedImageResult:
        """Generate a fresh 16:9 hero image for every topic, preferring Gemini image models."""
        visual_instruction = build_visual_prompt_generator_instruction(topic, user_notes=user_notes)
        visual_prompt, _ = self.generate_text_raw(prompt=visual_instruction, json_mode=False, temperature=0.9)
        visual_prompt = visual_prompt.strip().strip('"')
        visual_prompt = (
            f"{visual_prompt} Unique variation id {time.time_ns()} for topic '{topic}'. "
            "Create a newly composed scene, not a repeated template."
        )

        last_error: Exception | None = None
        quota_blocked = False
        for image_model in self._image_model_candidates():
            try:
                raw_bytes = self._invoke_image_model(image_model, visual_prompt)
                high_res_png, notion_png, width, height = optimize_png_bytes(raw_bytes)
                self._sticky_image_model = image_model
                return GeneratedImageResult(
                    png_bytes=high_res_png,
                    notion_png_bytes=notion_png,
                    visual_prompt=visual_prompt,
                    model_used=image_model,
                    width=width,
                    height=height,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Image generation failed on %s: %s", image_model, exc)
                last_error = exc
                err_text = str(exc)
                if "429" in err_text or "RESOURCE_EXHAUSTED" in err_text:
                    quota_blocked = True
                    if "limit: 0" in err_text:
                        break

        try:
            photo = fetch_topic_photo(
                topic=topic,
                visual_prompt=visual_prompt,
                unsplash_access_key=self.settings.unsplash_access_key,
                unsplash_app_name=self.settings.unsplash_app_name,
            )
            high_res_png, notion_png, width, height = optimize_png_bytes(photo.png_bytes)
            logger.warning(
                "Gemini image generation unavailable (%s); using %s photo fallback for query '%s'",
                last_error,
                photo.source,
                photo.query,
            )
            return GeneratedImageResult(
                png_bytes=high_res_png,
                notion_png_bytes=notion_png,
                visual_prompt=visual_prompt,
                model_used=f"{photo.source}-photo-fallback",
                width=width,
                height=height,
                attribution=photo.attribution,
            )
        except Exception as photo_exc:  # noqa: BLE001
            logger.warning("Photo fallback failed after Gemini image errors: %s", photo_exc)

        if quota_blocked or last_error is not None:
            fallback_bytes = self._render_editorial_fallback_banner(topic, visual_prompt)
            high_res_png, notion_png, width, height = optimize_png_bytes(fallback_bytes)
            return GeneratedImageResult(
                png_bytes=high_res_png,
                notion_png_bytes=notion_png,
                visual_prompt=visual_prompt,
                model_used=f"{self.settings.gemini_image_model} (unique-canvas-fallback)",
                width=width,
                height=height,
            )

        raise RuntimeError(f"All Gemini image models failed. Last error: {last_error}") from last_error

    def _render_editorial_fallback_banner(self, topic: str, visual_prompt: str) -> bytes:
        """Synthesize a unique topic-tailored zero-text 1600x900 editorial holographic illustration."""
        palette_prompt = (
            f'Select a distinct 4-color hex palette (bg_dark, bg_mid, accent_primary, accent_warm) matching this scene: '
            f'"{visual_prompt[:280]}" for topic "{topic}". '
            f'Return JSON only: {{"bg_dark":"#0f172a","bg_mid":"#1e3a5f","accent_primary":"#38bdf8","accent_warm":"#f59e0b"}}'
        )
        colors = {
            "bg_dark": (15, 23, 42),
            "bg_mid": (30, 58, 95),
            "accent_primary": (56, 189, 248),
            "accent_warm": (251, 191, 36),
        }
        try:
            raw_palette, _ = self.generate_text_raw(palette_prompt, json_mode=True, temperature=0.5)
            parsed = parse_json_payload(raw_palette)
            for key in tuple(colors.keys()):
                hex_val = str(parsed.get(key, "")).strip().lstrip("#")
                if len(hex_val) == 6:
                    colors[key] = (int(hex_val[0:2], 16), int(hex_val[2:4], 16), int(hex_val[4:6], 16))
        except Exception:  # noqa: BLE001
            pass

        w, h = 1600, 900
        base = Image.new("RGBA", (w, h), (*colors["bg_dark"], 255))
        grad = ImageDraw.Draw(base)
        c1, c2 = colors["bg_dark"], colors["bg_mid"]
        for y in range(h):
            t = y / h
            r = int(c1[0] * (1 - t) + c2[0] * t)
            g = int(c1[1] * (1 - t) + c2[1] * t)
            b = int(c1[2] * (1 - t) + c2[2] * t)
            grad.line([(0, y), (w, y)], fill=(r, g, b, 255))

        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glow)
        ap = colors["accent_primary"]
        aw = colors["accent_warm"]
        gdraw.ellipse((980, -120, 1720, 620), fill=(*aw, 100))
        gdraw.ellipse((180, 130, 980, 820), fill=(*ap, 82))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=85))
        base = Image.alpha_composite(base, glow)

        overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        seed = abs(hash(f"{topic}|{visual_prompt}|{time.time_ns()}"))
        shift_x = (seed % 90) - 45
        shift_y = ((seed // 90) % 70) - 35
        cards = [
            (220 + shift_x, 200 + shift_y, 640 + shift_x, 430 + shift_y),
            (450 - shift_x, 470 - shift_y, 900 - shift_x, 700 - shift_y),
            (850 + shift_y, 180 - shift_x, 1320 + shift_y, 425 - shift_x),
            (990 - shift_y, 475 + shift_x, 1380 - shift_y, 685 + shift_x),
        ]
        for x1, y1, x2, y2 in cards:
            odraw.rounded_rectangle((x1, y1, x2, y2), radius=24, fill=(255, 255, 255, 28), outline=(*ap, 150), width=3)
            odraw.rounded_rectangle((x1 + 30, y1 + 32, x1 + 120, y1 + 52), radius=10, fill=(*aw, 195))
            for idx in range(3):
                bar_y = y1 + 82 + idx * 38
                bar_w = int((x2 - x1 - 70) * (0.88 - idx * 0.16))
                odraw.rounded_rectangle((x1 + 30, bar_y, x1 + 30 + bar_w, bar_y + 18), radius=9, fill=(255, 255, 255, 78))

        nodes = [(640, 315), (800, 445), (850, 305), (990, 580), (450, 585)]
        for i in range(len(nodes) - 1):
            odraw.line([nodes[i], nodes[i + 1]], fill=(*ap, 180), width=4)
        for nx, ny in nodes:
            odraw.ellipse((nx - 15, ny - 15, nx + 15, ny + 15), fill=(*aw, 235), outline=(255, 255, 255, 220), width=3)

        composed = Image.alpha_composite(base, overlay).convert("RGB")
        out = io.BytesIO()
        composed.save(out, format="PNG", optimize=True)
        return out.getvalue()

    def _invoke_image_model(self, model_name: str, visual_prompt: str) -> bytes:
        response = self.image_client.models.generate_content(
            model=model_name,
            contents=visual_prompt,
            config=types.GenerateContentConfig(
                response_modalities=["IMAGE"],
                image_config=types.ImageConfig(aspect_ratio="16:9"),
            ),
        )
        for candidate in response.candidates or []:
            content = getattr(candidate, "content", None)
            if not content:
                continue
            for part in content.parts or []:
                inline_data = getattr(part, "inline_data", None)
                if inline_data and getattr(inline_data, "data", None):
                    data = inline_data.data
                    if isinstance(data, bytes):
                        return data
        raise RuntimeError(f"No inline image bytes returned by {model_name}")

    def run_unstructured_experiment_version(self, topic: str, version: str) -> tuple[str, dict[str, Any], str]:
        if version == "v1":
            prompt = build_v1_draft_prompt(topic)
        elif version == "v2":
            prompt = build_v2_revised_prompt(topic)
        else:
            raise ValueError(f"Unsupported unstructured version: {version}")

        raw_output, model_used = self.generate_text_raw(prompt=prompt, json_mode=False, temperature=0.7)
        parsed = parse_unstructured_three_platforms(raw_output)
        return raw_output, parsed, model_used

    @staticmethod
    def _strip_trailing_hashtag_lines(caption: str) -> str:
        lines = [line.rstrip() for line in caption.strip().splitlines()]
        while lines:
            last = lines[-1].strip()
            if not last:
                lines.pop()
                continue
            tokens = last.split()
            if tokens and all(tok.startswith("#") for tok in tokens):
                lines.pop()
            else:
                break
        return "\n".join(lines).strip()

    @staticmethod
    def _finalize_instagram_guard(caption: str, hashtags: list[str], topic: str) -> tuple[str, list[str]]:
        clean_caption = caption.strip()
        if "\n" not in clean_caption:
            sentences = re.split(r"(?<=[.!?])\s+", clean_caption)
            clean_caption = "\n\n".join(s for s in sentences if s)
        if len(clean_caption) > 350:
            clean_caption = clean_caption[:347].rstrip() + "…"
        elif len(clean_caption) < 200:
            extra = f"\n\n'{topic}' 시대, 오늘 여러분이 진짜 집중하고 싶은 일은 무엇인가요? 댓글로 함께 나눠요! ✨"
            clean_caption = (clean_caption + extra)[:345].strip()

        clean_tags = normalize_hashtags(hashtags)
        fallback_pool = [
            "#AI에이전트",
            "#직장인스타그램",
            "#업무자동화",
            "#생산성향상",
            "#2026트렌드",
            "#스마트워크",
            "#인공지능일상",
            "#칼퇴비결",
            "#디지털전환",
            "#미래업무",
            "#AI트렌드",
            "#오피스라이프",
        ]
        for candidate in fallback_pool:
            if len(clean_tags) >= 10:
                break
            if candidate.lower() not in {t.lower() for t in clean_tags}:
                clean_tags.append(candidate)
        if len(clean_tags) > 12:
            clean_tags = clean_tags[:10]
        return clean_caption, clean_tags


def parse_unstructured_three_platforms(raw_text: str) -> dict[str, Any]:
    """Best-effort parser to evaluate v1 and v2 plain-text multi-platform outputs."""
    pattern = re.compile(
        r"(?im)^\s*(?:#{1,3}\s*|\d+\.\s*)?\[?\s*(인스타그램|Instagram|구글\s*블로그|블로그|Blog|텔레그래프|Telegra\.ph|Telegraph)\s*\]?\s*:?\s*$"
    )
    matches = list(pattern.finditer(raw_text))
    sections: dict[str, str] = {"instagram": "", "blog": "", "telegraph": ""}

    if not matches:
        inline_pattern = re.compile(r"\[(인스타그램|블로그|텔레그래프|Telegra\.ph)\]")
        matches = list(inline_pattern.finditer(raw_text))

    for idx, match in enumerate(matches):
        label = match.group(1).lower()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
        chunk = raw_text[start:end].strip()
        if "인스타" in label or "instagram" in label:
            sections["instagram"] = chunk
        elif "블로그" in label or "blog" in label:
            sections["blog"] = chunk
        else:
            sections["telegraph"] = chunk

    ig_raw = sections["instagram"]
    ig_tags = normalize_hashtags(extract_hashtags(ig_raw))
    ig_caption = HASHTAG_PATTERN.sub("", ig_raw).strip()
    ig_metrics = validate_instagram_content(ig_caption, ig_tags)

    blog_raw = sections["blog"].strip()
    blog_lines = [ln for ln in blog_raw.splitlines() if ln.strip()]
    blog_title = blog_lines[0].lstrip("#").replace("제목:", "").strip() if blog_lines else ""
    blog_body = "\n".join(blog_lines[1:]).strip() if len(blog_lines) > 1 else blog_raw
    blog_metrics = validate_blog_content(blog_title, blog_body)

    tg_raw = sections["telegraph"].strip()
    tg_metrics = validate_telegraph_content(tg_raw)

    return {
        "parse_reliable": all(bool(v) for v in sections.values()),
        "instagram": {"caption": ig_caption, "hashtags": ig_tags, "metrics": ig_metrics},
        "blog": {"title": blog_title, "body": blog_body, "metrics": blog_metrics},
        "telegraph": {"text": tg_raw, "metrics": tg_metrics},
    }
