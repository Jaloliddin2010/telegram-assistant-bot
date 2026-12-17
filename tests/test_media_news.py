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
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.html_formatter import check_new_uzbek_alphabet_issues
from assistant.media_sender import TELEGRAM_CAPTION_LIMIT, send_news_media_post
from assistant.news_fetcher import (
    MAX_VIDEO_DURATION_SECONDS,
    MEDIA_NEWS_SOURCES,
    NEWS_SOURCES,
    UZ_AI_KEYWORDS,
    NewsItem,
    SourceConfig,
    _parse_rss_or_atom,
    enrich_item_media,
    extract_media_from_html,
    fetch_media_news_items,
    format_real_news_post_html,
    matches_keywords,
    prepare_real_news_post_html,
)
from assistant.scheduler import DailyChannelScheduler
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


def test_new_global_and_uzbek_sources_and_keyword_filter():
    urls = {s.url for s in MEDIA_NEWS_SOURCES}
    by_key = {s.key: s for s in MEDIA_NEWS_SOURCES}
    for required in (
        "https://deepmind.google/blog/rss.xml",
        "https://blog.google/innovation-and-ai/technology/ai/rss/",
        "https://aws.amazon.com/blogs/machine-learning/feed/",
        "https://rss.arxiv.org/rss/cs.AI",
        "https://openai.com/news/rss.xml",
        "https://huggingface.co/blog/feed.xml",
        "https://techcrunch.com/category/artificial-intelligence/feed/",
        "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
        "https://arstechnica.com/ai/feed/",
        "https://kun.uz/news/rss",
        "https://uza.uz/uz/rss",
        "https://www.gazeta.uz/ru/rss/",
    ):
        assert required in urls

    assert by_key["deepmind_blog"].keywords_filter == ()
    assert by_key["kun_uz"].keywords_filter == UZ_AI_KEYWORDS
    assert by_key["uza_uz"].keywords_filter == UZ_AI_KEYWORDS
    assert by_key["gazeta_uz"].keywords_filter == UZ_AI_KEYWORDS

    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=3)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    mixed_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Kun.uz</title>
      <item><title>Saidbek Toshkentda yangi bog' ochdi</title><link>https://kun.uz/1</link><pubDate>{recent}</pubDate></item>
      <item><title>Экономика России и экспорт товаров</title><link>https://kun.uz/2</link><pubDate>{recent}</pubDate></item>
      <item><title>Oʻzbekistonda sun’iy intellekt markazi ishga tushdi</title><link>https://kun.uz/3</link><pubDate>{recent}</pubDate></item>
      <item><title>Yangi OpenAI va Gemini agentlari taqdimoti</title><link>https://kun.uz/4</link><pubDate>{recent}</pubDate></item>
      <item><title>Развитие ИИ и ChatGPT в банках</title><link>https://kun.uz/5</link><pubDate>{recent}</pubDate></item>
    </channel></rss>"""
    kept = _parse_rss_or_atom(mixed_rss, by_key["kun_uz"], now - timedelta(days=7), max_items=10)
    kept_urls = [it.url for it in kept]
    assert kept_urls == ["https://kun.uz/3", "https://kun.uz/4", "https://kun.uz/5"]
    assert matches_keywords("Neyrotarmoqlar va mashinaviy o'qitish", UZ_AI_KEYWORDS) is True
    assert matches_keywords("Deep Learning asosida LLM", UZ_AI_KEYWORDS) is True
    assert matches_keywords("Main container repair schedule", UZ_AI_KEYWORDS) is False


@pytest.mark.asyncio
async def test_format_real_news_post_html_no_code_tags_translation_and_uzbek_alphabet():
    en_item = NewsItem(
        category="models",
        source_name="Google DeepMind Blog",
        title="Gemini updates for faster tool calls",
        url="https://deepmind.google/blog/gemini-updates",
        summary="New release reduces inference latency by 25%.",
        published_at=datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc),
    )
    gen = FakeGenerator(responses=[
        '{"title": "Tezkor tool chaqiruvlari uchun Gemini yangilanishi", '
        '"summary": "Yangi reliz inference kechikishini 25% ga kamaytiradi."}'
    ])
    html_en = await prepare_real_news_post_html(en_item, generator=gen)
    assert len(gen.calls) == 1
    assert "<code>" not in html_en
    assert "<pre>" not in html_en
    assert "<b>Tezkor tool çaqiruvlari uçun Gemini yangilanişi</b>" in html_en
    assert "Yangi reliz inference keçikişini 25% ga kamaytiradi." in html_en
    assert '<a href="https://deepmind.google/blog/gemini-updates">Manba</a>' in html_en
    assert check_new_uzbek_alphabet_issues(html_en) == []

    # Already Uzbek news -> applies to_new_uzbek_alphabet WITHOUT calling Gemini
    uz_item = NewsItem(
        category="models",
        source_name="Kun.uz",
        title="O'zbekistonda sun'iy intellekt bo'yicha yangi loyiha boshlandi",
        url="https://kun.uz/news/ai-1",
        summary="Shahar maktablarida chiroyli tizim ishga tushdi.",
        published_at=datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc),
    )
    html_uz = await prepare_real_news_post_html(uz_item, generator=gen)
    assert len(gen.calls) == 1  # No extra Gemini call
    assert "<code>" not in html_uz
    assert "<pre>" not in html_uz
    assert "<b>Özbekistonda sunʼiy intellekt böyiça yangi loyiha boşlandi</b>" in html_uz
    assert "Şahar maktablarida çiroyli tizim işga tuşdi." in html_uz
    assert check_new_uzbek_alphabet_issues(html_uz) == []

    # Synchronous formatter alone also omits <code>/<pre> and converts Uzbek text
    direct_html = format_real_news_post_html(uz_item)
    assert "<code>" not in direct_html
    assert "<pre>" not in direct_html
    assert check_new_uzbek_alphabet_issues(direct_html) == []


@pytest.mark.asyncio
async def test_scheduler_registers_0900_1400_and_deduplicates_sent_urls(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "media_sched.db")
    bot = MagicMock()
    sent_photo_msg = MagicMock(message_id=501)
    sent_text_msg = MagicMock(message_id=502)
    bot.send_photo = AsyncMock(return_value=sent_photo_msg)
    bot.send_message = AsyncMock(return_value=sent_text_msg)
    bot.send_video = AsyncMock()
    bot.send_animation = AsyncMock()

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generator = FakeGenerator(responses=[
        '{"title": "Birinchi AI xabar", "summary": "Qisqa xulosa 1."}',
        '{"title": "Ikkinchi AI xabar", "summary": "Qisqa xulosa 2."}',
    ])

    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=123456, db=db)
    sched.start()
    try:
        jobs = {job.id: job for job in sched.scheduler.get_jobs()}
        # Existing critical jobs remain intact
        assert "daily_channel_post_2000" in jobs
        assert "december_special_post_2300" in jobs
        assert "auto_db_backup_2330" in jobs
        # New 09:00 and 14:00 jobs registered in Asia/Tashkent
        assert "daily_media_news_0900" in jobs
        assert "daily_media_news_1400" in jobs
        f09 = {f.name: str(f) for f in jobs["daily_media_news_0900"].trigger.fields}
        f14 = {f.name: str(f) for f in jobs["daily_media_news_1400"].trigger.fields}
        assert f09["hour"] == "9" and f09["minute"] == "0"
        assert f14["hour"] == "14" and f14["minute"] == "0"
        assert str(jobs["daily_media_news_0900"].trigger.timezone) == "Asia/Tashkent"
        assert str(jobs["daily_media_news_1400"].trigger.timezone) == "Asia/Tashkent"
    finally:
        sched.shutdown()

    now = datetime.now(timezone.utc)
    d1 = (now - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    d2 = (now - timedelta(hours=5)).strftime("%a, %d %b %Y %H:%M:%S +0000")

    async def fake_fetch(url: str, timeout: float) -> Tuple[int, str, str]:
        if "openai.com/news/rss.xml" in url:
            return (
                200,
                f"""<?xml version="1.0" encoding="UTF-8"?>
                <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
                  <item>
                    <title>First AI Release</title>
                    <link>https://openai.com/index/first?utm_source=rss</link>
                    <description>First verified summary.</description>
                    <media:thumbnail url="https://openai.com/first.jpg" />
                    <pubDate>{d1}</pubDate>
                  </item>
                  <item>
                    <title>Second AI Release</title>
                    <link>https://openai.com/index/second</link>
                    <description>Second verified summary.</description>
                    <pubDate>{d2}</pubDate>
                  </item>
                </channel></rss>""",
                "application/rss+xml",
            )
        if url == "https://openai.com/index/second":
            return 200, "<html><body>No media tags</body></html>", "text/html"
        raise RuntimeError("offline")

    # 1st run (e.g. 09:00): sends newest item (First) as photo & records normalized URL
    ok1, _, data1 = await sched.publish_next_media_news(days=7, use_ai=True, url_fetcher=fake_fetch)
    assert ok1 is True
    assert data1["url"] == "https://openai.com/index/first?utm_source=rss"
    assert bot.send_photo.await_count == 1
    assert db.is_media_news_sent("https://openai.com/index/first") is True

    # 2nd run (e.g. 14:00): skips already-sent URL (despite ?utm_source) and sends Second via send_message fallback
    ok2, _, data2 = await sched.publish_next_media_news(days=7, use_ai=True, url_fetcher=fake_fetch)
    assert ok2 is True
    assert data2["url"] == "https://openai.com/index/second"
    assert bot.send_message.await_count == 1
    assert db.is_media_news_sent("https://openai.com/index/second") is True

    # 3rd run: all items already sent -> logs and skips gracefully without sending duplicate
    ok3, msg3, data3 = await sched.publish_next_media_news(days=7, use_ai=True, url_fetcher=fake_fetch)
    assert ok3 is False
    assert data3 is None
    assert "topilmadi" in msg3.lower()
    assert bot.send_photo.await_count == 1
    assert bot.send_message.await_count == 1

    # Distinct YouTube ?v= video IDs must NOT collide in URL dedup
    assert db.record_sent_media_news(
        url="https://www.youtube.com/watch?v=vidAAA", title="YT 1", source_name="YT"
    ) is True
    assert db.is_media_news_sent("https://www.youtube.com/watch?v=vidAAA") is True
    assert db.is_media_news_sent("https://www.youtube.com/watch?v=vidBBB") is False


@pytest.mark.asyncio
async def test_global_it_feeds_spot_uz_filtering_boundaries_and_ru_translation():
    urls = {s.url for s in MEDIA_NEWS_SOURCES}
    by_key = {s.key: s for s in MEDIA_NEWS_SOURCES}
    for required in (
        "https://github.blog/feed/",
        "https://blog.cloudflare.com/rss/",
        "https://stackoverflow.blog/feed/",
        "https://engineering.fb.com/feed/",
        "https://www.spot.uz/ru/rss/",
    ):
        assert required in urls

    assert by_key["github_blog"].keywords_filter == ()
    assert by_key["cloudflare_blog"].keywords_filter == ()
    assert by_key["stackoverflow_blog"].keywords_filter == ()
    assert by_key["meta_engineering"].keywords_filter == ()
    assert by_key["spot_uz"].keywords_filter == UZ_AI_KEYWORDS

    # Word-boundary checks for short IT/ИТ/API tokens and expanded AI+IT keywords
    for should_match in (
        "O'zbekistonda IT Park rezidentlari soni oshdi",
        "Yangi backend va DevOps dasturchilar jamoasi",
        "Kiberxavfsizlik va cloud server infratuzilmasi",
        "Startap va fintex loyihalar uchun ochiq API",
        "Развитие ИТ и стартап экосистемы в Ташкенте",
        "Курсы программирование и кибербезопасность в облако",
        "Frontend hamda GitHub Actions avtomatlashtirish",
    ):
        assert matches_keywords(should_match, UZ_AI_KEYWORDS) is True, should_match

    for should_reject in (
        "Kredit va iqtisodiyot bo'yicha yig'ilish o'tkazildi",
        "Официальный визит и развитие кредитования",
        "Rapid capital growth in agriculture",
        "Xitoy bilan savdo aylanmasi oshdi",
    ):
        assert matches_keywords(should_reject, UZ_AI_KEYWORDS) is False, should_reject

    # Spot.uz Russian feed keeps IT items, rejects non-IT items, and translates RU -> New Uzbek via Gemini
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    recent = (now - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    spot_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Spot.uz</title>
      <item>
        <title>Официальный визит делегации и рост кредитов</title>
        <link>https://www.spot.uz/ru/2026/12/18/non-it/</link>
        <description>Экономика и банковский кредит.</description>
        <pubDate>{recent}</pubDate>
      </item>
      <item>
        <title>Резиденты IT Park запустили облачный стартап на базе API</title>
        <link>https://www.spot.uz/ru/2026/12/18/it-startup/</link>
        <description>Новый финтех-сервис для бизнеса.</description>
        <pubDate>{recent}</pubDate>
      </item>
    </channel></rss>"""
    kept = _parse_rss_or_atom(spot_rss, by_key["spot_uz"], now - timedelta(days=7), max_items=10)
    assert len(kept) == 1
    assert kept[0].url == "https://www.spot.uz/ru/2026/12/18/it-startup/"

    gen = FakeGenerator(responses=[
        '{"title": "IT Park rezidentlari API asosidagi cloud startapini ishga tushirdi", '
        '"summary": "Biznes uchun yangi fintex xizmati taqdim etildi."}'
    ])
    html_spot = await prepare_real_news_post_html(kept[0], generator=gen)
    assert len(gen.calls) == 1
    assert "<code>" not in html_spot
    assert "<pre>" not in html_spot
    assert "<b>IT Park rezidentlari API asosidagi cloud startapini işga tuşirdi</b>" in html_spot
    assert "Biznes uçun yangi fintex xizmati taqdim etildi." in html_spot
    assert '<a href="https://www.spot.uz/ru/2026/12/18/it-startup/">Manba</a>' in html_spot
    assert check_new_uzbek_alphabet_issues(html_spot) == []


@pytest.mark.asyncio
async def test_news_media_preview_skips_sent_urls_rotates_source_and_advances_cursor(tmp_path: Path):
    profile = tmp_path / "profile.md"
    profile.write_text("Jaloliddin\n", encoding="utf-8")
    db = ContentQueueDB(tmp_path / "preview_cursor.db")
    # Mark Verge #1 as ALREADY sent (so DB last source = 'The Verge AI' and Verge #1 must be excluded!)
    db.record_sent_media_news(
        url="https://www.theverge.com/ai/verge-already-sent",
        title="Already Sent Verge Story",
        source_name="The Verge AI",
        media_type="photo",
    )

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
    assistant = Assistant(settings, FakeGenerator(responses=[
        '{"title": "TechCrunch xabari", "summary": "Qisqa 1."}',
        '{"title": "Verge ikkinchi xabar", "summary": "Qisqa 2."}',
        '{"title": "OpenAI yangiligi", "summary": "Qisqa 3."}',
        '{"title": "TechCrunch xabari", "summary": "Qisqa 1."}',
    ]))
    dp = Dispatcher()
    dp.include_router(build_router(assistant, queue_db=db))

    now = datetime.now(timezone.utc)
    pool = [
        NewsItem(
            category="models",
            source_name="The Verge AI",
            title="Already Sent Verge Story",
            url="https://www.theverge.com/ai/verge-already-sent?utm_source=rss",
            summary="Old sent.",
            published_at=now - timedelta(minutes=10),
        ),
        NewsItem(
            category="models",
            source_name="The Verge AI",
            title="Newer Verge Story",
            url="https://www.theverge.com/ai/verge-2",
            summary="Verge 2.",
            published_at=now - timedelta(minutes=20),
        ),
        NewsItem(
            category="models",
            source_name="TechCrunch AI",
            title="Fresh TechCrunch Story",
            url="https://techcrunch.com/ai/tc-1",
            summary="TC 1.",
            published_at=now - timedelta(minutes=30),
        ),
        NewsItem(
            category="models",
            source_name="OpenAI News",
            title="OpenAI Tool Update",
            url="https://openai.com/news/oa-1",
            summary="OA 1.",
            published_at=now - timedelta(minutes=40),
        ),
    ]

    async def fake_fetch_media_news_items(
        *,
        days: int = 7,
        limit: int = 5,
        exclude_urls: Optional[set[str]] = None,
        last_source_name: Optional[str] = None,
        **kwargs: Any,
    ) -> List[NewsItem]:
        from assistant.news_fetcher import _normalize_url, _order_with_source_rotation
        excl = {_normalize_url(u) for u in (exclude_urls or set()) if u}
        cands = [it for it in pool if _normalize_url(it.url) not in excl]
        return _order_with_source_rotation(cands, last_source_name=last_source_name)[:limit]

    async def _call_preview(msg_id: int) -> str:
        before = len(session.requests)
        await dp.feed_update(
            bot,
            Update(
                update_id=msg_id,
                message=Message(
                    message_id=msg_id,
                    date=datetime.now(),
                    chat=Chat(id=123456, type="private"),
                    from_user=User(id=123456, is_bot=False, first_name="Owner"),
                    text="/news_media",
                    entities=[MessageEntity(type="bot_command", offset=0, length=11)],
                ),
            ),
        )
        new_msgs = [r.text for r in session.requests[before:] if isinstance(r, SendMessage)]
        return new_msgs[-1]

    with patch("assistant.handlers.fetch_media_news_items", side_effect=fake_fetch_media_news_items):
        # 1st preview: excludes already-sent Verge #1, and rotates away from DB last source ('The Verge AI') -> TechCrunch AI!
        p1 = await _call_preview(101)
        assert "verge-already-sent" not in p1
        assert "https://techcrunch.com/ai/tc-1" in p1

        # 2nd preview: cursor excludes TC-1 and rotates away from TechCrunch -> Verge #2!
        p2 = await _call_preview(102)
        assert "https://www.theverge.com/ai/verge-2" in p2

        # 3rd preview: cursor excludes TC-1 & Verge #2 -> OpenAI News!
        p3 = await _call_preview(103)
        assert "https://openai.com/news/oa-1" in p3

        # Distinct preview on every consecutive call
        assert len({p1, p2, p3}) == 3

        # 4th preview: all remaining unsent items were previewed once -> cursor wraps cleanly (never shows already-sent or repeats p3!)
        p4 = await _call_preview(104)
        assert "verge-already-sent" not in p4
        assert "https://openai.com/news/oa-1" not in p4
        assert "https://www.theverge.com/ai/verge-2" in p4


@pytest.mark.asyncio
async def test_publish_next_media_news_rotates_away_from_last_sent_source(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "rotate_sched.db")
    # Simulate The Verge AI was just sent recently
    db.record_sent_media_news(
        url="https://www.theverge.com/ai/old-verge",
        title="Old Verge",
        source_name="The Verge AI",
        media_type="message",
    )

    bot = MagicMock()
    bot.send_message = AsyncMock(return_value=MagicMock(message_id=700))
    bot.send_photo = AsyncMock()
    bot.send_video = AsyncMock()
    bot.send_animation = AsyncMock()

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generator = FakeGenerator(responses=[
        '{"title": "HF yangi modeli", "summary": "Qisqa."}',
        '{"title": "Yangi Verge xabari", "summary": "Qisqa."}',
    ])

    now = datetime.now(timezone.utc)
    d_verge = (now - timedelta(minutes=15)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    d_hf = (now - timedelta(minutes=30)).strftime("%a, %d %b %Y %H:%M:%S +0000")

    async def fake_fetch(url: str, timeout: float) -> Tuple[int, str, str]:
        if "theverge.com/rss" in url:
            return (
                200,
                f"""<rss version="2.0"><channel><title>The Verge AI</title>
                  <item><title>Latest Verge AI</title><link>https://www.theverge.com/ai/latest</link><pubDate>{d_verge}</pubDate></item>
                </channel></rss>""",
                "application/rss+xml",
            )
        if "huggingface.co/blog/feed.xml" in url:
            return (
                200,
                f"""<rss version="2.0"><channel><title>Hugging Face Blog</title>
                  <item><title>Fresh HF Blog Post</title><link>https://huggingface.co/blog/fresh</link><pubDate>{d_hf}</pubDate></item>
                </channel></rss>""",
                "application/rss+xml",
            )
        if url in ("https://huggingface.co/blog/fresh", "https://www.theverge.com/ai/latest"):
            return 200, "<html><body>plain</body></html>", "text/html"
        raise RuntimeError("offline")

    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=123456, db=db)

    # Even though Verge item is newer (15m ago vs 30m ago), DB last source is 'The Verge AI' -> rotates to 'Hugging Face Blog'!
    ok1, _, data1 = await sched.publish_next_media_news(days=7, use_ai=True, url_fetcher=fake_fetch)
    assert ok1 is True
    assert data1["source_name"] == "Hugging Face Blog"
    assert db.get_last_sent_media_news_source() == "Hugging Face Blog"

    # Next run rotates away from 'Hugging Face Blog' -> picks 'The Verge AI'!
    ok2, _, data2 = await sched.publish_next_media_news(days=7, use_ai=True, url_fetcher=fake_fetch)
    assert ok2 is True
    assert data2["source_name"] == "The Verge AI"
    assert db.get_last_sent_media_news_source() == "The Verge AI"


