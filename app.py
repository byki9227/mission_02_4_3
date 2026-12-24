"""Vercel FastAPI entrypoint. Re-exports the OmniPost ASGI application."""

from src.web_app import app

__all__ = ["app"]
