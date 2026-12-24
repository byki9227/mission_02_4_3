"""Tests for install icons and PWA metadata used by Android, iOS, and desktop."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.web_app import app


def test_home_page_exposes_install_icon_metadata() -> None:
    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    assert 'rel="manifest"' in html
    assert "/manifest.webmanifest" in html
    assert "apple-touch-icon" in html
    assert "/icons/ios/apple-touch-icon-180.png" in html
    assert "/favicon.ico" in html
    assert "navigator.serviceWorker.register('/sw.js')" in html


def test_manifest_lists_android_ios_and_desktop_icons() -> None:
    client = TestClient(app)
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert "manifest" in response.headers.get("content-type", "")
    payload = response.json()
    sources = {icon["src"] for icon in payload["icons"]}
    purposes = {icon.get("purpose") for icon in payload["icons"]}
    assert payload["display"] == "standalone"
    assert "/icons/android/android-launcher-192.png" in sources
    assert "/icons/android/android-maskable-512.png" in sources
    assert "/icons/desktop/desktop-icon-512.png" in sources
    assert "/icons/ios/apple-touch-icon-180.png" in sources
    assert "maskable" in purposes


def test_install_icon_files_are_served() -> None:
    client = TestClient(app)
    paths = [
        "/favicon.ico",
        "/apple-touch-icon.png",
        "/sw.js",
        "/icons/android/android-launcher-192.png",
        "/icons/android/android-maskable-512.png",
        "/icons/ios/apple-touch-icon-180.png",
        "/icons/desktop/desktop-icon-256.png",
        "/icons/desktop/favicon-32.png",
        "/icons/master/omnipost-icon-1024.png",
    ]
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.content, path


def test_unknown_icon_path_is_rejected() -> None:
    client = TestClient(app)
    assert client.get("/icons/unknown/android-launcher-192.png").status_code == 404
    assert client.get("/icons/android/missing.png").status_code == 404
