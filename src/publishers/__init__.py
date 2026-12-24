"""Real-time social & blog publishing package (Instagram, Google Blogger, Telegra.ph) for OmniPost."""

from src.publishers.base import BasePublisher, PublishRequest, PublishResult
from src.publishers.blog_publisher import (
    BlogPublisher,
    build_blogger_oauth_authorize_url,
    exchange_blogger_auth_code,
)
from src.publishers.image_host import ConvertedJpegAsset, PublicImageHost, convert_png_to_instagram_jpeg
from src.publishers.instagram_publisher import InstagramPublisher
from src.publishers.manager import PublishManager
from src.publishers.telegraph_publisher import TelegraphPublisher

__all__ = [
    "BasePublisher",
    "BlogPublisher",
    "ConvertedJpegAsset",
    "InstagramPublisher",
    "PublicImageHost",
    "PublishManager",
    "PublishRequest",
    "PublishResult",
    "TelegraphPublisher",
    "build_blogger_oauth_authorize_url",
    "convert_png_to_instagram_jpeg",
    "exchange_blogger_auth_code",
]
