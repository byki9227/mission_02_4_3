"""PNG-to-JPEG converter with Instagram aspect-ratio validation and public HTTPS uploader (ImgBB, Cloudinary, GCS)."""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from src.config import BASE_DIR, RUNTIME_DIR, Settings

IG_MIN_ASPECT_RATIO = 0.8
IG_MAX_ASPECT_RATIO = 1.91
IG_MAX_JPEG_BYTES = 8 * 1024 * 1024


@dataclass
class ConvertedJpegAsset:
    """Metadata and temporary file path for a validated RGB JPEG ready for social upload."""

    jpeg_path: Path
    width: int
    height: int
    aspect_ratio: float
    size_bytes: int
    quality_used: int

    def cleanup(self) -> None:
        try:
            if self.jpeg_path.exists():
                self.jpeg_path.unlink()
        except OSError:
            pass


def resolve_image_path(raw_path: str | Path | None) -> Path:
    """Resolve relative or absolute image path safely against project BASE_DIR."""
    if not raw_path:
        raise FileNotFoundError("Image path is empty.")
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        runtime_candidate = (RUNTIME_DIR / candidate).resolve()
        bundled_candidate = (BASE_DIR / candidate).resolve()
        candidate = runtime_candidate if runtime_candidate.exists() else bundled_candidate
    if not candidate.exists():
        raise FileNotFoundError(f"Image file not found: {candidate}")
    return candidate


def convert_png_to_instagram_jpeg(
    source_path: str | Path,
    *,
    quality: int = 90,
    max_bytes: int = IG_MAX_JPEG_BYTES,
    validate_ig_ratio: bool = True,
) -> ConvertedJpegAsset:
    """Convert PNG/image to RGB JPEG <=8MB and validate Instagram aspect ratio (0.8 ~ 1.91)."""
    resolved = resolve_image_path(source_path)

    with Image.open(resolved) as img:
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            alpha_img = img.convert("RGBA")
            white_bg = Image.new("RGBA", alpha_img.size, (255, 255, 255, 255))
            rgb_img = Image.alpha_composite(white_bg, alpha_img).convert("RGB")
        else:
            rgb_img = img.convert("RGB")

        width, height = rgb_img.size
        if width <= 0 or height <= 0:
            raise ValueError("Invalid image dimensions.")

        aspect_ratio = round(width / height, 4)
        if validate_ig_ratio and not (IG_MIN_ASPECT_RATIO <= (width / height) <= IG_MAX_ASPECT_RATIO):
            raise ValueError(
                f"Image aspect ratio {aspect_ratio} ({width}x{height}) is outside Instagram allowed range "
                f"{IG_MIN_ASPECT_RATIO}..{IG_MAX_ASPECT_RATIO}."
            )

        quality_candidates = [quality, 85, 78, 70, 60]
        encoded_bytes: bytes = b""
        chosen_quality = quality

        for q in quality_candidates:
            buf = io.BytesIO()
            rgb_img.save(buf, format="JPEG", quality=q, optimize=True)
            data = buf.getvalue()
            encoded_bytes = data
            chosen_quality = q
            if len(data) <= max_bytes:
                break

        if len(encoded_bytes) > max_bytes:
            # Progressive downscale only if still over 8MB
            resized = rgb_img.resize((max(640, width // 2), max(360, height // 2)), Image.Resampling.LANCZOS)
            width, height = resized.size
            buf = io.BytesIO()
            resized.save(buf, format="JPEG", quality=82, optimize=True)
            encoded_bytes = buf.getvalue()
            chosen_quality = 82

    fd, temp_name = tempfile.mkstemp(prefix="social_publish_", suffix=".jpg")
    os.close(fd)
    temp_path = Path(temp_name)
    temp_path.write_bytes(encoded_bytes)

    return ConvertedJpegAsset(
        jpeg_path=temp_path,
        width=width,
        height=height,
        aspect_ratio=round(width / height, 4),
        size_bytes=len(encoded_bytes),
        quality_used=chosen_quality,
    )


class PublicImageHost:
    """Upload temporary JPEG to a public HTTPS URL via ImgBB, Cloudinary, or Google Cloud Storage."""

    SUPPORTED_PROVIDERS = ("imgbb", "cloudinary", "gcs")

    def __init__(self, settings: Settings, session: requests.Session | None = None) -> None:
        self.settings = settings
        self.provider = (settings.image_host_provider or "imgbb").strip().lower()
        self.session = session or requests.Session()
        self._cache_lock = threading.Lock()
        self._url_cache: dict[tuple[str, int, bool], tuple[str, dict[str, Any]]] = {}

    def check_credentials(self) -> tuple[bool, list[str]]:
        """Check whether required environment variables for the selected IMAGE_HOST_PROVIDER are set."""
        if self.provider == "imgbb":
            missing = [] if self.settings.imgbb_api_key else ["IMGBB_API_KEY"]
            return len(missing) == 0, missing

        if self.provider == "cloudinary":
            missing = []
            if not self.settings.cloudinary_cloud_name:
                missing.append("CLOUDINARY_CLOUD_NAME")
            if not self.settings.cloudinary_api_key:
                missing.append("CLOUDINARY_API_KEY")
            if not self.settings.cloudinary_api_secret:
                missing.append("CLOUDINARY_API_SECRET")
            return len(missing) == 0, missing

        if self.provider == "gcs":
            missing = []
            if not self.settings.gcs_bucket_name:
                missing.append("GCS_BUCKET_NAME")
            if not self.settings.google_application_credentials:
                missing.append("GOOGLE_APPLICATION_CREDENTIALS")
            return len(missing) == 0, missing

        return False, [f"Unsupported IMAGE_HOST_PROVIDER={self.provider}"]

    def upload_for_instagram(self, source_path: str | Path, *, dry_run: bool = True) -> tuple[str, dict[str, Any]]:
        """Convert PNG to validated Instagram JPEG and upload (cached across simultaneous multi-channel batch runs)."""
        return self.upload_public_jpeg(source_path, dry_run=dry_run, validate_ig_ratio=True)

    def upload_public_jpeg(
        self,
        source_path: str | Path,
        *,
        dry_run: bool = True,
        validate_ig_ratio: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        """Convert local image to RGB JPEG and upload once per file revision to public HTTPS storage."""
        resolved = resolve_image_path(source_path)
        cache_key = (str(resolved), resolved.stat().st_mtime_ns, dry_run)
        if not validate_ig_ratio:
            with self._cache_lock:
                cached = self._url_cache.get(cache_key)
                if cached is not None:
                    return cached[0], dict(cached[1])

        asset = convert_png_to_instagram_jpeg(resolved, quality=90, validate_ig_ratio=validate_ig_ratio)
        with self._cache_lock:
            cached = self._url_cache.get(cache_key)
            if cached is not None:
                asset.cleanup()
                return cached[0], dict(cached[1])

        configured, missing = self.check_credentials()
        diagnostics: dict[str, Any] = {
            "image_host_provider": self.provider,
            "image_host_configured": configured,
            "image_host_missing_keys": missing,
            "jpeg_dimensions": f"{asset.width}x{asset.height}",
            "aspect_ratio": asset.aspect_ratio,
            "jpeg_size_bytes": asset.size_bytes,
            "jpeg_quality": asset.quality_used,
        }
        try:
            if dry_run:
                mock_url = f"https://dry-run-cdn.example.com/{self.provider}/hero_{asset.width}x{asset.height}.jpg"
                diagnostics["hosted_jpeg_url"] = mock_url
                return mock_url, diagnostics

            if not configured:
                raise RuntimeError(
                    f"Image host ({self.provider}) credentials missing: {', '.join(missing)}"
                )

            if self.provider == "imgbb":
                public_url = self._upload_imgbb(asset.jpeg_path)
            elif self.provider == "cloudinary":
                public_url = self._upload_cloudinary(asset.jpeg_path)
            elif self.provider == "gcs":
                public_url = self._upload_gcs(asset.jpeg_path)
            else:
                raise ValueError(f"Unsupported IMAGE_HOST_PROVIDER: {self.provider}")

            if not public_url.startswith("https://"):
                raise RuntimeError(f"Hosted image URL is not HTTPS: {public_url}")

            diagnostics["hosted_jpeg_url"] = public_url
            with self._cache_lock:
                self._url_cache[cache_key] = (public_url, dict(diagnostics))
            return public_url, diagnostics
        finally:
            asset.cleanup()

    def _upload_imgbb(self, jpeg_path: Path) -> str:
        with jpeg_path.open("rb") as fh:
            resp = self.session.post(
                "https://api.imgbb.com/1/upload",
                data={"key": self.settings.imgbb_api_key},
                files={"image": ("hero_image.jpg", fh, "image/jpeg")},
                timeout=30,
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"ImgBB upload failed ({resp.status_code}): {resp.text[:200]}")
        payload = resp.json()
        url = str((payload.get("data") or {}).get("url") or "").strip()
        if not url:
            raise RuntimeError("ImgBB response did not include data.url")
        return url.replace("http://", "https://", 1)

    def _upload_cloudinary(self, jpeg_path: Path) -> str:
        timestamp = str(int(time.time()))
        to_sign = f"timestamp={timestamp}{self.settings.cloudinary_api_secret}"
        signature = hashlib.sha1(to_sign.encode("utf-8")).hexdigest()
        endpoint = f"https://api.cloudinary.com/v1_1/{self.settings.cloudinary_cloud_name}/image/upload"
        with jpeg_path.open("rb") as fh:
            resp = self.session.post(
                endpoint,
                data={
                    "api_key": self.settings.cloudinary_api_key,
                    "timestamp": timestamp,
                    "signature": signature,
                },
                files={"file": ("hero_image.jpg", fh, "image/jpeg")},
                timeout=30,
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"Cloudinary upload failed ({resp.status_code}): {resp.text[:200]}")
        secure_url = str(resp.json().get("secure_url") or "").strip()
        if not secure_url:
            raise RuntimeError("Cloudinary response did not include secure_url")
        return secure_url

    def _upload_gcs(self, jpeg_path: Path) -> str:
        try:
            from google.cloud import storage  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("google-cloud-storage package is required when IMAGE_HOST_PROVIDER=gcs") from exc

        client = storage.Client.from_service_account_json(self.settings.google_application_credentials)
        bucket = client.bucket(self.settings.gcs_bucket_name)
        blob_name = f"social-auto/hero_{uuid.uuid4().hex[:12]}.jpg"
        blob = bucket.blob(blob_name)
        blob.upload_from_filename(str(jpeg_path), content_type="image/jpeg")
        return f"https://storage.googleapis.com/{self.settings.gcs_bucket_name}/{blob_name}"
