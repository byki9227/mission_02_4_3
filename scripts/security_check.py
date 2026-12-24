"""Comprehensive security scanner checking committable project files for leaked API keys, tokens, emails, or local user paths."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent

EXCLUDED_DIRS = {".git", "__pycache__", ".venv", "venv", "ENV", ".pytest_cache", ".idea", ".vscode"}
EXCLUDED_FILES = {".env", ".notion_state.json", ".gemini_model_state.json", ".x_oauth2_state.json"}
BINARY_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".ico", ".pyc", ".ttf", ".otf"}

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Google Gemini API Key (AIza...)", re.compile(r"AIza[0-9A-Za-z\-_]{20,}")),
    ("Google OAuth Client Secret (GOCSPX-...)", re.compile(r"GOCSPX-[0-9A-Za-z\-_]{15,}")),
    ("Google OAuth Refresh Token (1//...)", re.compile(r"\b1//[0-9A-Za-z\-_]{25,}\b")),
    ("Notion Integration Token (ntn_...)", re.compile(r"\bntn_[0-9A-Za-z]{15,}")),
    ("Notion Legacy Secret (secret_...)", re.compile(r"\bsecret_[0-9A-Za-z]{15,}")),
    ("Meta/Instagram Graph Access Token (EAA.../IGAA...)", re.compile(r"\b(?:EAA|IGAA|IGQV)[0-9A-Za-z\-_]{25,}\b")),
    ("Cloudinary Connection URI", re.compile(r"cloudinary://[0-9]{6,}:[A-Za-z0-9_\-]{10,}@[A-Za-z0-9_\-]+")),
    ("ImgBB 32-Hex API Key Assignment", re.compile(r"(?i)IMGBB_API_KEY\s*=\s*['\"]?[0-9a-f]{32}['\"]?")),
    ("Telegra.ph Access Token Assignment", re.compile(r"(?i)TELEGRAPH_ACCESS_TOKEN\s*=\s*['\"]?[0-9a-f]{40,}['\"]?")),
    ("Bearer Token Literal", re.compile(r"Bearer\s+(?:ntn_|secret_|AIza|EAA|ya29\.)[0-9A-Za-z\-_.]+")),
    ("Email Address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("Windows User Home Path", re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s\"']+")),
    ("macOS/Linux User Home Path", re.compile(r"/(?:Users|home)/[^/\s\"']+")),
]

SAFE_PLACEHOLDERS = {
    "your_gemini_api_key_here",
    "your_notion_integration_secret_here",
    "your_target_notion_page_id_here",
}

SENSITIVE_ENV_KEYS = (
    "GEMINI_API_KEY",
    "NOTION_API_KEY",
    "IMGBB_API_KEY",
    "CLOUDINARY_API_KEY",
    "CLOUDINARY_API_SECRET",
    "IG_ACCESS_TOKEN",
    "BLOGGER_CLIENT_SECRET",
    "BLOGGER_REFRESH_TOKEN",
    "TELEGRAPH_ACCESS_TOKEN",
)


def load_active_secrets() -> list[tuple[str, str]]:
    """Load real secret values from .env (if present) to verify zero literal leakage across files."""
    env_file = ROOT_DIR / ".env"
    if not env_file.exists():
        return []
    raw = dotenv_values(env_file)
    secrets: list[tuple[str, str]] = []
    for key in SENSITIVE_ENV_KEYS:
        val = (raw.get(key) or "").strip()
        if len(val) >= 10 and val not in SAFE_PLACEHOLDERS:
            secrets.append((f"Literal {key} from .env", val))
            if key == "NOTION_PAGE_ID":
                compact = val.replace("-", "")
                if len(compact) >= 16:
                    secrets.append((f"Compact {key} from .env", compact))
    return secrets


def iter_committable_text_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRS and not d.startswith(".env")]
        for fname in filenames:
            if fname in EXCLUDED_FILES or (fname.startswith(".env.") and fname != ".env.example"):
                continue
            fpath = Path(dirpath) / fname
            if fpath.suffix.lower() in BINARY_EXTENSIONS:
                continue
            files.append(fpath)
    return sorted(files)


def run_security_scan() -> int:
    active_secrets = load_active_secrets()
    scanned_files = iter_committable_text_files(ROOT_DIR)
    findings: list[str] = []

    for fpath in scanned_files:
        rel_path = fpath.relative_to(ROOT_DIR)
        is_scanner_self = rel_path.as_posix() == "scripts/security_check.py"
        try:
            content = fpath.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for label, secret_val in active_secrets:
            if secret_val in content:
                findings.append(f"[CRITICAL] {rel_path}: Contains {label}")

        if is_scanner_self:
            continue

        for line_no, line in enumerate(content.splitlines(), start=1):
            for label, regex in PATTERNS:
                match = regex.search(line)
                if match:
                    snippet = match.group(0)
                    masked = snippet[:6] + "***REDACTED***"
                    findings.append(f"[ALERT] {rel_path}:{line_no} -> {label} ({masked})")

    print(f"Security Check Completed: Scanned {len(scanned_files)} committable text files.")
    if findings:
        print("FAILED - Sensitive data detected:")
        for item in findings:
            print("  -", item)
        return 1

    print("PASSED - Zero API keys, social tokens, personal emails, or user home paths detected!")
    return 0


if __name__ == "__main__":
    sys.exit(run_security_scan())
