"""Tests for real-source AI news RSS feeds, media extraction, duration caps, and Telegram media dispatch."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText, SendAnimation, SendMessage, SendPhoto, SendVideo
from aiogram.types import Chat, Message, MessageEntity, Update, User

from assistant.config import Settings
from assistant.handlers import build_router
from assistant.media_sender import TELEGRAM_CAPTION_LIMIT, send_news_media_post
from assistant.news_fetcher import (
    MAX_VIDEO_DURATION_SECONDS,
    MEDIA_NEWS_SOURCES,
    NEWS_SOURCES,
    NewsItem,
    SourceConfig,
    _parse_rss_or_atom,
    enrich_item_media,
    extract_media_from_html,
    fetch_media_news_items,
    format_real_news_post_html,
)
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


def test_media_news_sources_include_all_required_real_feeds():
    urls = {s.url for s in MEDIA_NEWS_SOURCES}
    names = " | ".join(s.name for s in MEDIA_NEWS_SOURCES)
    assert "https://openai.com/news/rss.xml" in urls
    assert "https://huggingface.co/blog/feed.xml" in urls
    assert "https://blogs.nvidia.com/feed/" in urls
    assert any("techcrunch.com/category/artificial-intelligence/feed" in u for u in urls)
    assert any("theverge.com/rss" in u for u in urls)
    assert any("arstechnica.com/ai/feed" in u for u in urls)
    assert any("techcrunch.com/video/feed" in u for u in urls)
    assert any("youtube.com/feeds/videos.xml?channel_id=UCLKPca3kwwd-B59HNr-_lvA" in u for u in urls)
    assert any("youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg" in u for u in urls)
    assert "AI Engineer" in names
    assert "Two Minute Papers" in names
    for src in MEDIA_NEWS_SOURCES:
        assert src in NEWS_SOURCES


def test_openai_rss_sorts_by_date_descending():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    d_old = (now - timedelta(days=5)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    d_mid = (now - timedelta(days=3)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    d_new = (now - timedelta(hours=6)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>OpenAI News</title>
      <item><title>Older Post</title><link>https://openai.com/index/older</link><pubDate>{d_old}</pubDate></item>
      <item><title>Newest Post</title><link>https://openai.com/index/newest</link><pubDate>{d_new}</pubDate></item>
      <item><title>Middle Post</title><link>https://openai.com/index/middle</link><pubDate>{d_mid}</pubDate></item>
    </channel></rss>"""
    src = SourceConfig("openai_news", "models", "OpenAI News", "https://openai.com/news/rss.xml", "rss")
    items = _parse_rss_or_atom(xml, src, now - timedelta(days=7), max_items=2)
    assert [it.title for it in items] == ["Newest Post", "Middle Post"]


def test_huggingface_guid_permalink_url_when_link_missing():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(days=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Hugging Face Blog</title>
      <item>
        <title>Open-Weight Inference Update</title>
        <guid isPermaLink="true">https://huggingface.co/blog/open-weight-inference</guid>
        <description>Real benchmark summary.</description>
        <pubDate>{recent}</pubDate>
      </item>
      <item>
        <title>Non-permalink GUID Item</title>
        <guid isPermaLink="false">urn:hf:item-123</guid>
        <pubDate>{recent}</pubDate>
      </item>
    </channel></rss>"""
    src = SourceConfig("hf_blog", "open_weight", "Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "rss")
    items = _parse_rss_or_atom(xml, src, now - timedelta(days=7))
    by_title = {it.title: it for it in items}
    assert by_title["Open-Weight Inference Update"].url == "https://huggingface.co/blog/open-weight-inference"
    assert by_title["Non-permalink GUID Item"].url == "https://huggingface.co/blog/feed.xml"


def test_rss_media_tags_enclosure_media_content_thumbnail_and_overlong_video():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=10)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
      <channel><title>Tech Feed</title>
        <item>
          <title>Short MP4 Clip</title>
          <link>https://example.com/short</link>
          <enclosure url="https://cdn.example.com/clip.mp4" type="video/mp4" duration="95" />
          <media:thumbnail url="https://cdn.example.com/clip.jpg" />
          <pubDate>{recent}</pubDate>
        </item>
        <item>
          <title>Too Long Video</title>
          <link>https://example.com/long</link>
          <media:content url="https://cdn.example.com/long.mp4" type="video/mp4" duration="245" />
          <media:thumbnail url="https://cdn.example.com/long-thumb.jpg" />
          <pubDate>{recent}</pubDate>
        </item>
        <item>
          <title>GIF Demo</title>
          <link>https://example.com/gif</link>
          <enclosure url="https://cdn.example.com/demo.gif" type="image/gif" />
          <pubDate>{recent}</pubDate>
        </item>
      </channel>
    </rss>"""
    src = SourceConfig("tc", "dev_tools", "TechCrunch Videos", "https://techcrunch.com/video/feed/", "rss")
    items = _parse_rss_or_atom(xml, src, now - timedelta(days=7))
    by_title = {it.title: it for it in items}

    short = by_title["Short MP4 Clip"]
    assert short.media_type == "video"
    assert short.media_url == "https://cdn.example.com/clip.mp4"
    assert short.duration_seconds == 95

    long_v = by_title["Too Long Video"]
    assert long_v.duration_seconds == 245
    assert long_v.duration_seconds > MAX_VIDEO_DURATION_SECONDS
    assert long_v.media_type == "photo"
    assert long_v.media_url == "https://cdn.example.com/long-thumb.jpg"

    gif = by_title["GIF Demo"]
    assert gif.media_type == "animation"
    assert gif.media_url == "https://cdn.example.com/demo.gif"


def test_youtube_atom_feed_always_uses_thumbnail_photo_never_video():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=4)).isoformat().replace("+00:00", "Z")
    atom = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
      <title>AI Engineer</title>
      <entry>
        <title>Building Reliable Agents</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=abc123XYZ"/>
        <published>{recent}</published>
        <media:group>
          <media:content url="https://www.youtube.com/v/abc123XYZ.mp4" type="video/mp4" />
          <media:thumbnail url="https://i.ytimg.com/vi/abc123XYZ/hqdefault.jpg" />
          <media:description>Real talk summary from feed.</media:description>
        </media:group>
      </entry>
    </feed>"""
    src = SourceConfig("yt", "agents", "AI Engineer (YouTube)", "https://www.youtube.com/feeds/videos.xml?channel_id=UCLKPca3kwwd-B59HNr-_lvA", "rss")
    items = _parse_rss_or_atom(atom, src, now - timedelta(days=7))
    assert len(items) == 1
    it = items[0]
    assert it.media_type == "photo"
    assert it.media_url == "https://i.ytimg.com/vi/abc123XYZ/hqdefault.jpg"
    assert it.summary == "Real talk summary from feed."
    post_html = format_real_news_post_html(it)
    assert "YouTube" in post_html
    assert "https://www.youtube.com/watch?v=abc123XYZ" in post_html


def test_extract_media_from_html_og_video_source_og_image_and_duration_cap():
    # 1. og:video short MP4 (<= 180s)
    html_short_vid = """
    <html><head>
      <meta property="og:video:url" content="https://cdn.example.com/demo.mp4" />
      <meta property="og:video:duration" content="120" />
      <meta property="og:image" content="https://cdn.example.com/poster.jpg" />
    </head></html>"""
    m1 = extract_media_from_html(html_short_vid, "https://example.com/post")
    assert m1["media_type"] == "video"
    assert m1["media_url"] == "https://cdn.example.com/demo.mp4"
    assert m1["duration_seconds"] == 120

    # 2. <video><source src="..."></video> with ISO-8601 duration > 180s -> thumbnail fallback
    html_long_vid = """
    <html><head>
      <meta content="https://cdn.example.com/long-thumb.png" property="og:image" />
      <script type="application/ld+json">{"duration": "PT4M10S"}</script>
    </head><body>
      <video><source src="/media/talk.mp4" type="video/mp4"></video>
    </body></html>"""
    m2 = extract_media_from_html(html_long_vid, "https://example.com/talk")
    assert m2["duration_seconds"] == 250
    assert m2["media_type"] == "photo"
    assert m2["media_url"] == "https://cdn.example.com/long-thumb.png"

    # 3. No video, twitter:image relative URL fallback
    html_img_only = """
    <html><head>
      <meta name="twitter:image" content="/assets/card.webp" />
    </head></html>"""
    m3 = extract_media_from_html(html_img_only, "https://example.com/articles/1")
    assert m3["media_type"] == "photo"
    assert m3["media_url"] == "https://example.com/assets/card.webp"


@pytest.mark.asyncio
async def test_enrich_item_media_uses_5s_timeout_and_respects_rss_overlong_duration():
    seen_timeouts: List[float] = []

    async def fake_fetch(url: str, timeout: float) -> Tuple[int, str, str]:
        seen_timeouts.append(timeout)
        return (
            200,
            '<meta property="og:video" content="https://cdn.example.com/full.mp4">'
            '<meta property="og:image" content="https://cdn.example.com/thumb.jpg">',
            "text/html",
        )

    item_no_media = NewsItem(category="models", source_name="OpenAI News", title="Release", url="https://openai.com/index/x")
    await enrich_item_media(item_no_media, url_fetcher=fake_fetch)
    assert seen_timeouts == [5.0]
    assert item_no_media.media_type == "video"
    assert item_no_media.media_url == "https://cdn.example.com/full.mp4"

    # RSS knew video was 240s long without thumbnail -> must only adopt og:image, NOT og:video
    item_overlong = NewsItem(
        category="models",
        source_name="NVIDIA Blog",
        title="Keynote",
        url="https://blogs.nvidia.com/keynote",
        duration_seconds=240,
    )
    await enrich_item_media(item_overlong, url_fetcher=fake_fetch)
    assert item_overlong.media_type == "photo"
    assert item_overlong.media_url == "https://cdn.example.com/thumb.jpg"


@pytest.mark.asyncio
async def test_fetch_media_news_items_survives_broken_feed():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")

    async def fake_fetch(url: str, timeout: float) -> Tuple[int, str, str]:
        if "openai.com/news/rss.xml" in url:
            return (
                200,
                f'<rss version="2.0"><channel><item><title>Live OpenAI Update</title>'
                f'<link>https://openai.com/index/live</link><pubDate>{recent}</pubDate></item></channel></rss>',
                "application/rss+xml",
            )
        if url == "https://openai.com/index/live":
            return (200, '<meta property="og:image" content="https://openai.com/live.jpg">', "text/html")
        raise RuntimeError("Simulated feed failure")

    items = await fetch_media_news_items(limit=3, url_fetcher=fake_fetch, now_dt=now)
    assert len(items) == 1
    assert items[0].title == "Live OpenAI Update"
    assert items[0].media_type == "photo"
    assert items[0].media_url == "https://openai.com/live.jpg"


@pytest.mark.asyncio
async def test_send_news_media_post_routing_and_fallbacks():
    # 1. Direct MP4 <= 180s -> send_video
    bot1 = MagicMock()
    bot1.send_video = AsyncMock(return_value="v_msg")
    bot1.send_message = AsyncMock(return_value="m_msg")
    kind1, _ = await send_news_media_post(
        bot1, -1001, "<b>Short</b>",
        media_url="https://cdn.example.com/s.mp4", media_type="video", duration_seconds=90,
    )
    assert kind1 == "video"
    bot1.send_video.assert_awaited_once()
    bot1.send_message.assert_not_awaited()

    # 2. Direct MP4 > 180s -> thumbnail send_photo
    bot2 = MagicMock()
    bot2.send_video = AsyncMock()
    bot2.send_photo = AsyncMock(return_value="p_msg")
    kind2, _ = await send_news_media_post(
        bot2, -1001, "<b>Long</b>",
        media_url="https://cdn.example.com/long.mp4", media_type="video",
        thumbnail_url="https://cdn.example.com/t.jpg", duration_seconds=220,
    )
    assert kind2 == "photo"
    bot2.send_video.assert_not_awaited()
    bot2.send_photo.assert_awaited_once()

    # 3. Direct GIF -> send_animation
    bot3 = MagicMock()
    bot3.send_animation = AsyncMock(return_value="a_msg")
    kind3, _ = await send_news_media_post(
        bot3, -1001, "<b>Anim</b>",
        media_url="https://cdn.example.com/a.gif", media_type="animation",
    )
    assert kind3 == "animation"
    bot3.send_animation.assert_awaited_once()

    # 4. Caption > 1024 -> send_message(parse_mode="HTML")
    bot4 = MagicMock()
    bot4.send_photo = AsyncMock()
    bot4.send_message = AsyncMock(return_value="m_msg")
    long_html = "A" * (TELEGRAM_CAPTION_LIMIT + 50)
    kind4, _ = await send_news_media_post(
        bot4, -1001, long_html,
        media_url="https://cdn.example.com/img.jpg", media_type="photo",
    )
    assert kind4 == "message"
    bot4.send_photo.assert_not_awaited()
    assert bot4.send_message.call_args.kwargs["parse_mode"] == "HTML"

    # 5. Telegram rejects media URL -> silent fallback send_message(parse_mode="HTML")
    bot5 = MagicMock()
    bot5.send_photo = AsyncMock(side_effect=RuntimeError("WEBPAGE_MEDIA_EMPTY"))
    bot5.send_message = AsyncMock(return_value="m_msg")
    kind5, _ = await send_news_media_post(
        bot5, -1001, "<b>Post</b>",
        media_url="https://cdn.example.com/bad.jpg", media_type="photo",
    )
    assert kind5 == "message"
    assert bot5.send_message.call_args.kwargs["parse_mode"] == "HTML"

    # 6. No media at all -> send_message(parse_mode="HTML")
    bot6 = MagicMock()
    bot6.send_message = AsyncMock(return_value="m_msg")
    kind6, _ = await send_news_media_post(bot6, -1001, "<b>Text only</b>")
    assert kind6 == "message"
    assert bot6.send_message.call_args.kwargs["parse_mode"] == "HTML"


class _MountedMediaSession(RecordingSession):
    async def make_request(self, bot: Bot, method: Any, timeout: Optional[int] = None) -> Any:
        if isinstance(method, (SendPhoto, SendVideo, SendAnimation, EditMessageText)):
            self.requests.append(method)
            cid = getattr(method, "chat_id", 1)
            mid = self.next_message_id + 1
            self.next_message_id = mid
            return Message(message_id=mid, date=datetime.now(), chat=Chat(id=cid, type="private"), text="ok").as_(bot)
        res = await super().make_request(bot, method, timeout=timeout)
        return res.as_(bot) if isinstance(res, Message) else res


@pytest.mark.asyncio
async def test_news_media_command_owner_only_and_stranger_ignored(tmp_path: Path):
    profile = tmp_path / "profile.md"
    profile.write_text("Jaloliddin\n", encoding="utf-8")
    settings = Settings(
        owner_id=123456,
        bot_token="123456789:ABCdefGHIjklMNOpqrsTUVwxyz",
        gemini_api_key="fake",
        data_dir=tmp_path / "data",
        profile_path=profile,
        channel_id="@Jumanazarov_Coder",
    )
    session = _MountedMediaSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator())
    dp = Dispatcher()
    dp.include_router(build_router(assistant))

    sample_item = NewsItem(
        category="models",
        source_name="OpenAI News",
        title="Real Release",
        url="https://openai.com/index/real",
        summary="Verified summary.",
        published_at=datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
        media_url="https://openai.com/real.jpg",
        media_type="photo",
        thumbnail_url="https://openai.com/real.jpg",
    )

    with patch("assistant.handlers.fetch_media_news_items", AsyncMock(return_value=[sample_item])):
        # Stranger ignored
        await dp.feed_update(
            bot,
            Update(
                update_id=1,
                message=Message(
                    message_id=1, date=datetime.now(),
                    chat=Chat(id=999, type="private"),
                    from_user=User(id=999, is_bot=False, first_name="Stranger"),
                    text="/news_media",
                    entities=[MessageEntity(type="bot_command", offset=0, length=11)],
                ),
            ),
        )
        assert not session.requests

        # Owner gets real photo preview
        await dp.feed_update(
            bot,
            Update(
                update_id=2,
                message=Message(
                    message_id=2, date=datetime.now(),
                    chat=Chat(id=123456, type="private"),
                    from_user=User(id=123456, is_bot=False, first_name="Owner"),
                    text="/news_media",
                    entities=[MessageEntity(type="bot_command", offset=0, length=11)],
                ),
            ),
        )
        photos = [r for r in session.requests if isinstance(r, SendPhoto)]
        assert len(photos) == 1
        assert photos[0].photo == "https://openai.com/real.jpg"
        assert photos[0].parse_mode == "HTML"
