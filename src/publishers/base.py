"""Abstract publisher interface and request/response data models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class PublishRequest:
    """Normalized publish request for a single target platform."""

    platform: str
    text: str = ""
    title: str = ""
    body: str = ""
    image_path: str | None = None
    dry_run: bool = True
    blog_status: str = "draft"
    attach_image: bool = True
    notion_row_id: str | None = None


@dataclass
class PublishResult:
    """Execution outcome for a single platform publish operation."""

    platform: str
    provider: str
    success: bool
    dry_run: bool
    published_url: str = ""
    post_id: str = ""
    message: str = ""
    error: str = ""
    elapsed_ms: int = 0
    diagnostics: dict[str, Any] = field(default_factory=dict)
    notion_synced: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BasePublisher(ABC):
    """Base contract implemented by X, Instagram, and Blog publishers."""

    platform_name: str = "unknown"
    provider_name: str = "unknown"

    @abstractmethod
    def check_credentials(self) -> tuple[bool, list[str]]:
        """Return (is_configured, missing_env_var_names) without exposing secret values."""

    @abstractmethod
    def publish(self, request: PublishRequest) -> PublishResult:
        """Validate payload and execute either a Dry-Run simulation or Live publication."""
