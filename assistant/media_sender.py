"""Safe Telegram sender for real internet news photos, GIFs, and short MP4 videos.

Enforces the 3-minute (180s) MP4 limit, keeps YouTube links as thumbnail + link,
and silently falls back to send_message(parse_mode="HTML") whenever caption > 1024
characters or Telegram rejects a media URL so posts are never lost.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Tuple

from aiogram.types import LinkPreviewOptions

from assistant.news_fetcher import (
    MAX_VIDEO_DURATION_SECONDS,
    is_direct_gif_url,
    is_direct_mp4_url,
    is_youtube_url,
)

logger = logging.getLogger("media_sender")

TELEGRAM_CAPTION_LIMIT = 1024


def _resolve_dispatch_media(
    *,
    media_url: Optional[str],
    media_type: Optional[str],
    thumbnail_url: Optional[str],
    duration_seconds: Optional[int],
    article_url: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Return (effective_url, effective_type) obeying YouTube and <=180s MP4 rules."""
    m_url = (media_url or "").strip() or None
    t_url = (thumbnail_url or "").strip() or None
    m_type = (media_type or "").strip().lower() or None

    if m_url and not m_url.startswith(("http://", "https://")):
        m_url = None
    if t_url and not t_url.startswith(("http://", "https://")):
        t_url = None

    # YouTube links are always sent as thumbnail photo + link, never downloaded as video
    if is_youtube_url(article_url) or is_youtube_url(m_url):
        return (t_url, "photo") if t_url else (None, None)

    if m_type == "video" and m_url:
        if duration_seconds is not None and duration_seconds > MAX_VIDEO_DURATION_SECONDS:
            return (t_url, "photo") if t_url else (None, None)
        if not is_direct_mp4_url(m_url):
            return (t_url, "photo") if t_url else (None, None)
        return (m_url, "video")

    if m_type == "animation" and m_url and is_direct_gif_url(m_url):
        return (m_url, "animation")

    if m_type == "photo" and m_url:
        return (m_url, "photo")

    if t_url:
        return (t_url, "photo")

    return (None, None)


async def send_news_media_post(
    bot: Any,
    chat_id: int | str,
    text_html: str,
    *,
    media_url: Optional[str] = None,
    media_type: Optional[str] = None,
    thumbnail_url: Optional[str] = None,
    duration_seconds: Optional[int] = None,
    article_url: Optional[str] = None,
    disable_link_preview: bool = True,
) -> Tuple[str, Any]:
    """Send a grounded news post using video/animation/photo when safe, else silent HTML text fallback."""
    eff_url, eff_type = _resolve_dispatch_media(
        media_url=media_url,
        media_type=media_type,
        thumbnail_url=thumbnail_url,
        duration_seconds=duration_seconds,
        article_url=article_url,
    )

    if eff_url and eff_type and len(text_html) <= TELEGRAM_CAPTION_LIMIT:
        try:
            if eff_type == "video":
                msg = await bot.send_video(
                    chat_id=chat_id,
                    video=eff_url,
                    caption=text_html,
                    parse_mode="HTML",
                )
                return "video", msg
            if eff_type == "animation":
                msg = await bot.send_animation(
                    chat_id=chat_id,
                    animation=eff_url,
                    caption=text_html,
                    parse_mode="HTML",
                )
                return "animation", msg
            if eff_type == "photo":
                msg = await bot.send_photo(
                    chat_id=chat_id,
                    photo=eff_url,
                    caption=text_html,
                    parse_mode="HTML",
                )
                return "photo", msg
        except Exception as exc:
            logger.warning(
                f"Media send ({eff_type}) failed for {eff_url} ({exc}), falling back to send_message."
            )

    msg = await bot.send_message(
        chat_id=chat_id,
        text=text_html,
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=disable_link_preview),
    )
    return "message", msg
