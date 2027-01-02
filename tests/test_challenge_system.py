"""Tests for the 30-day cover generator, Markdown prompts, and weekly scheduler."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from PIL import Image

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router, build_start_keyboard
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession

from challenge_config import (
    CHALLENGE_DAYS,
    CURATED_RSS_SOURCES,
    REQUIRED_FOOTER,
    TELEGRAM_CAPTION_LIMIT,
    WEEKLY_SCHEDULE,
)
from challenge_prompts import (
    REQUIRED_FOOTER_HTML,
    SYSTEM_PROMPT,
    build_challenge_day_prompt,
    build_daily_news_prompt,
    build_sunday_digest_prompt,
    markdown_to_telegram_html,
    postprocess_telegram_html,
    postprocess_telegram_markdown,
    validate_telegram_html_post,
    validate_telegram_markdown_post,
)
from challenge_schedule import (
    ChallengeChannelScheduler,
    ChallengeStateStore,
    build_challenge_day_fallback_markdown,
    fetch_curated_ai_news,
    fetch_top_github_repo,
)
from make_cover import (
    FontNotFoundError,
    generate_demo_covers,
    get_font_download_instructions,
    make_cover,
    should_use_template_2,
)


def test_make_cover_generates_days_1_to_4_and_alternates_templates(tmp_path: Path):
    expected_t2 = {3, 4, 7, 8, 11, 12, 15, 16, 19, 20, 23, 24, 27, 28}
    for d in range(1, 31):
        assert should_use_template_2(d) is (d in expected_t2)

    paths = generate_demo_covers((1, 2, 3, 4), output_dir=tmp_path)
    assert [p.name for p in paths] == ["day_1.jpg", "day_2.jpg", "day_3.jpg", "day_4.jpg"]
    for p in paths:
        assert p.is_file()
        with Image.open(p) as im:
            assert im.format == "JPEG"
            assert im.size == (1344, 756)

    # Very long topic on both templates must auto-scale without crashing
    long_out_t1 = make_cover(
        26,
        "Multi-Agent Tizimlarda Handoff, Critic Agent va Token Xarajatlarini Optimizatsiya Qiliş",
        output_dir=tmp_path,
    )
    long_out_t2 = make_cover(
        27,
        "Multi-Agent Tizimlarda Handoff, Critic Agent va Token Xarajatlarini Optimizatsiya Qiliş",
        output_dir=tmp_path,
    )
    assert long_out_t1.is_file()
    assert long_out_t2.is_file()


def test_make_cover_missing_fonts_shows_terminal_download_instructions(tmp_path: Path):
    empty_fonts = tmp_path / "empty_fonts"
    empty_fonts.mkdir()
    with pytest.raises(FontNotFoundError) as exc_info:
        make_cover(1, "AI Asoslari", fonts_dir=empty_fonts, output_dir=tmp_path)

    msg = str(exc_info.value)
    assert "PressStart2P-Regular.ttf" in msg
    assert "Silkscreen-Bold.ttf" in msg
    assert "PressStart2P-Regular.ttf" in get_font_download_instructions(empty_fonts)


def test_30_day_curriculum_and_weekly_schedule_complete():
    assert len(CHALLENGE_DAYS) == 30
    assert sorted(CHALLENGE_DAYS) == list(range(1, 31))
    assert [d for d, item in CHALLENGE_DAYS.items() if item.is_release_day] == [10, 17, 24, 30]

    assert len(CURATED_RSS_SOURCES) == 5
    source_names = [s.name for s in CURATED_RSS_SOURCES]
    assert "OpenAI News" in source_names
    assert "Anthropic News & Engineering" in source_names
    assert "Google AI Blog" in source_names
    assert "Simon Willison / TLDR AI" in source_names
    assert "Cursor / GitHub Blog" in source_names

    slots = {(s.day_of_week, s.hour, s.minute) for s in WEEKLY_SCHEDULE}
    assert ("*", 10, 0) in slots
    assert ("*", 20, 0) in slots
    assert ("sat", 12, 0) in slots
    assert ("sun", 15, 0) in slots


def test_system_prompt_and_markdown_postprocessing_rules():
    assert "ö, ğ, ş, ç" in SYSTEM_PROMPT
    assert REQUIRED_FOOTER in SYSTEM_PROMPT
    assert "1024" in SYSTEM_PROMPT

    raw_oversized = (
        "⚡️ **Katta til modellari shunday ishlaydi va g'oyani o'zgartiradi!**\n\n"
        "*Bu qisqa xulosa va tahlil.* Batafsil manba: https://openai.com/news/test\n\n"
        + ("Yangi amaliy qadamlar va `system_prompt` sozlamalari haqida batafsil matn. " * 25)
        + "\n> 🎯 **Topshiriq:** Bugun bitta `API` ulab ko'ring. 🔥 💻 🚀"
    )
    processed = postprocess_telegram_markdown(raw_oversized, is_caption=True, ensure_footer=True)
    assert len(processed) <= TELEGRAM_CAPTION_LIMIT
    assert REQUIRED_FOOTER in processed
    assert "[Manba](https://openai.com/news/test)" in processed
    assert "`system_prompt`" in processed
    # Bare https:// outside hidden markdown link must not remain
    ok, issues = validate_telegram_markdown_post(processed, is_caption=True)
    assert ok, f"Validation issues: {issues}"

    fallback = build_challenge_day_fallback_markdown(CHALLENGE_DAYS[1])
    ok_fb, issues_fb = validate_telegram_html_post(fallback, is_caption=True)
    assert ok_fb, f"Fallback HTML validation issues: {issues_fb}"

    # Verify prompt builders accept inputs cleanly
    _, news_usr = build_daily_news_prompt(
        {"title": "GPT Update", "source_name": "OpenAI News", "url": "https://openai.com/a", "summary": "New release"}
    )
    assert "#Modellar" in SYSTEM_PROMPT or "10:00" in news_usr
    _, day_usr = build_challenge_day_prompt(CHALLENGE_DAYS[8])
    assert "Chunking" in day_usr
    _, dig_usr = build_sunday_digest_prompt(
        [{"source_name": "OpenAI News", "title": "Update", "url": "https://openai.com/a"}],
        week_num=1,
    )
    assert "#dayjest" in dig_usr


@pytest.mark.asyncio
async def test_fetch_curated_ai_news_filters_48h_and_github_min_stars():
    now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
    recent_date = (now - timedelta(hours=12)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    stale_date = (now - timedelta(hours=96)).strftime("%a, %d %b %Y %H:%M:%S GMT")

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>OpenAI</title>
      <item>
        <title>Recent AI Agent Spec</title>
        <link>https://openai.com/news/recent-agent</link>
        <pubDate>{recent_date}</pubDate>
        <description>Fresh engineering update.</description>
      </item>
      <item>
        <title>Old Archive Post</title>
        <link>https://openai.com/news/old-archive</link>
        <pubDate>{stale_date}</pubDate>
        <description>Too old for 48h window.</description>
      </item>
    </channel></rss>"""

    async def fake_http_get(url: str) -> str:
        if "openai.com" in url:
            return rss_xml
        if "api.github.com" in url:
            return json.dumps(
                {
                    "items": [
                        {
                            "full_name": "small/repo",
                            "html_url": "https://github.com/small/repo",
                            "stargazers_count": 2500,
                            "description": "Below 10k",
                            "language": "Python",
                        },
                        {
                            "full_name": "langchain-ai/langgraph",
                            "html_url": "https://github.com/langchain-ai/langgraph",
                            "stargazers_count": 14500,
                            "description": "Build stateful multi-actor LLM agents.",
                            "language": "Python",
                        },
                    ]
                }
            )
        raise RuntimeError("unreachable mock source")

    items = await fetch_curated_ai_news(hours=48, http_get=fake_http_get, now=now)
    assert len(items) == 1
    assert items[0].title == "Recent AI Agent Spec"

    repo = await fetch_top_github_repo(min_stars=10_000, http_get=fake_http_get)
    assert repo is not None
    assert repo["full_name"] == "langchain-ai/langgraph"
    assert repo["stars"] >= 10_000


@pytest.mark.asyncio
async def test_scheduler_registers_jobs_and_publishes_day_1_with_photo(tmp_path: Path):
    fake_bot = AsyncMock()
    sched = ChallengeChannelScheduler(
        bot=fake_bot,
        channel_id="@Jumanazarov_Coder",
        state_store=ChallengeStateStore(tmp_path / "state.json"),
        output_dir=tmp_path / "output",
    )
    sched.register_jobs()
    jobs = {job.id for job in sched.scheduler.get_jobs()}
    assert jobs == {
        "daily_curated_ai_news_1000",
        "daily_challenge_30_2000",
        "saturday_poll_or_github_1200",
        "sunday_weekly_digest_1500",
    }

    res = await sched.publish_next_challenge_day()
    assert res["status"] == "ok"
    assert res["day"] == 1
    assert Path(res["cover_path"]).is_file()
    assert len(res["caption"]) <= TELEGRAM_CAPTION_LIMIT
    assert fake_bot.send_photo.await_count == 1
    kwargs = fake_bot.send_photo.call_args.kwargs
    assert kwargs["parse_mode"] == "HTML"
    assert "@Jumanazarov_Coder" in kwargs["caption"]
    assert '<a href="https://t.me/ltzz_999">Aloqa</a>' in kwargs["caption"]
    assert "<blockquote>" in kwargs["caption"]
    assert kwargs["chat_id"] == "@Jumanazarov_Coder"


def test_markdown_to_telegram_html_preserves_underscores_quotes_and_links():
    sample = (
        "🚀 **1-kun: AI, LLM va Token**\n\n"
        "💻 **Poydevor**\n"
        "*Qisqa xulosa va izoh.*\n\n"
        "**Terminlar:** `system_prompt` `AI` <v1>\n\n"
        "> 🎯 **Topşiriq:** Bugun `API` ulab köring.\n"
        "> Ikkinçi qator quote.\n\n"
        "#AIEngineering | @Jumanazarov_Coder | [Aloqa](https://t.me/ltzz_999)"
    )
    rendered = markdown_to_telegram_html(sample)
    assert "<b>1-kun: AI, LLM va Token</b>" in rendered
    assert "<i>Qisqa xulosa va izoh.</i>" in rendered
    assert "<code>system_prompt</code>" in rendered
    assert "&lt;v1&gt;" in rendered
    assert "<blockquote>🎯 <b>Topşiriq:</b> Bugun <code>API</code> ulab köring.\nIkkinçi qator quote.</blockquote>" in rendered
    assert "@Jumanazarov_Coder" in rendered
    assert '<a href="https://t.me/ltzz_999">Aloqa</a>' in rendered

    html_post = postprocess_telegram_html(sample, is_caption=True, ensure_footer=True)
    assert len(html_post) <= TELEGRAM_CAPTION_LIMIT
    assert REQUIRED_FOOTER_HTML in html_post
    assert "@Jumanazarov_Coder" in html_post
    assert "<blockquote>" in html_post


@pytest.mark.asyncio
async def test_start_menu_inline_buttons_and_challenge_commands(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-TEST-TOKEN",
        gemini_api_key="test-key",
        data_dir=tmp_path / "data",
        profile_path=tmp_path / "profile.md",
        channel_id="@Jumanazarov_Coder",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")
    db = ContentQueueDB(db_path=tmp_path / "bot.db")
    session = RecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator(responses=["ok"]))

    now = datetime.now(timezone.utc)
    pub_rfc = (now - timedelta(hours=3)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>OpenAI</title>
      <item>
        <title>OpenAI Agents Kit</title>
        <link>https://openai.com/news/agents-kit</link>
        <pubDate>{pub_rfc}</pubDate>
        <description>New agent orchestration toolkit.</description>
      </item>
    </channel></rss>"""

    async def fake_http_get(url: str) -> str:
        if "openai.com" in url:
            return rss_xml
        if "api.github.com" in url:
            return json.dumps(
                {
                    "items": [
                        {
                            "full_name": "browser-use/browser-use",
                            "html_url": "https://github.com/browser-use/browser-use",
                            "stargazers_count": 32000,
                            "description": "Make websites accessible for AI agents.",
                            "language": "Python",
                        }
                    ]
                }
            )
        raise RuntimeError("mock offline")

    csched = ChallengeChannelScheduler(
        bot=bot,
        channel_id="@Jumanazarov_Coder",
        channel_resolver=lambda: assistant.channel_store.channel_id or "@Jumanazarov_Coder",
        http_get=fake_http_get,
        state_store=ChallengeStateStore(tmp_path / "challenge_state.json"),
        output_dir=tmp_path / "output",
    )

    dp = Dispatcher()
    dp.include_router(
        build_router(
            assistant,
            queue_db=db,
            challenge_scheduler=csched,
        )
    )

    owner = User(id=settings.owner_id, is_bot=False, first_name="Jaloliddin")
    owner_chat = Chat(id=settings.owner_id, type="private")
    stranger = User(id=999111, is_bot=False, first_name="Other")
    stranger_chat = Chat(id=999111, type="private")

    uid = 1

    async def send_cmd(text: str, *, user: User = owner, chat: Chat = owner_chat) -> None:
        nonlocal uid
        uid += 1
        await dp.feed_update(
            bot,
            Update(
                update_id=uid,
                message=Message(
                    message_id=uid,
                    date=datetime.now(),
                    chat=chat,
                    from_user=user,
                    text=text,
                ),
            ),
        )

    async def send_cb(data: str, *, user: User = owner) -> None:
        nonlocal uid
        uid += 1
        anchor_msg = Message(
            message_id=500 + uid,
            date=datetime.now(),
            chat=owner_chat,
            from_user=owner,
            text="Menu",
        )
        await dp.feed_update(
            bot,
            Update(
                update_id=uid,
                callback_query=CallbackQuery(
                    id=f"cb_{uid}",
                    from_user=user,
                    chat_instance="ci_1",
                    message=anchor_msg,
                    data=data,
                ),
            ),
        )

    # 1. /start cleans legacy /special & attaches all 6 inline buttons
    await send_cmd("/start")
    start_req = [r for r in session.requests if isinstance(r, SendMessage)][-1]
    assert "/special" not in start_req.text
    assert "/preview_special" not in start_req.text
    for expected_cmd in ("/next_preview", "/day_preview", "/next_now", "/digest_preview", "/github_preview", "/stats"):
        assert expected_cmd in start_req.text

    kb = build_start_keyboard()
    cb_datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert cb_datas == [
        "next_preview",
        "next_now_confirm",
        "show_queue",
        "digest_preview",
        "github_preview",
        "show_stats",
    ]

    # 2. Stranger cannot run owner commands or callbacks
    before_stranger = len(session.requests)
    await send_cmd("/next_preview", user=stranger, chat=stranger_chat)
    await send_cmd("/day_preview 1", user=stranger, chat=stranger_chat)
    await send_cmd("/next_now", user=stranger, chat=stranger_chat)
    await send_cmd("/digest_preview", user=stranger, chat=stranger_chat)
    await send_cmd("/github_preview", user=stranger, chat=stranger_chat)
    assert len(session.requests) == before_stranger

    await send_cb("next_now_exec", user=stranger)
    # Stranger callback only gets answerCallbackQuery alert ("Ruxsat berilmagan."), nothing sent to owner or channel
    assert not any(
        isinstance(r, (SendMessage, SendPhoto, EditMessageText))
        for r in session.requests[before_stranger:]
    )

    # 3. /next_preview and callback 'next_preview' send cover photo + caption to owner DM only
    before_np = len(session.requests)
    await send_cmd("/next_preview")
    await send_cb("next_preview")
    assert not any(
        isinstance(r, (SendMessage, SendPhoto)) and str(r.chat_id) == "@Jumanazarov_Coder"
        for r in session.requests[before_np:]
    )

    # 4. /day_preview 2 (Template 1) and /day_preview 3 (Template 2) send HTML cover photo + caption strictly to owner DM
    await send_cmd("/day_preview 2")
    await send_cmd("/day_preview 3")
    day_photos = [r for r in session.requests if isinstance(r, SendPhoto) and r.chat_id == settings.owner_id]
    assert len(day_photos) >= 2
    assert all(p.parse_mode == "HTML" for p in day_photos)
    assert all("@Jumanazarov_Coder" in p.caption and '<a href="https://t.me/ltzz_999">Aloqa</a>' in p.caption for p in day_photos)
    assert all("<blockquote>" in p.caption for p in day_photos)
    assert any("2-kun" in p.caption.lower() and len(p.caption) <= TELEGRAM_CAPTION_LIMIT for p in day_photos)
    assert any("3-kun" in p.caption.lower() and len(p.caption) <= TELEGRAM_CAPTION_LIMIT for p in day_photos)

    # 5. /digest_preview & /github_preview send HTML previews to owner DM
    await send_cmd("/digest_preview")
    digest_msg = [r for r in session.requests if isinstance(r, SendMessage)][-1]
    assert digest_msg.chat_id == settings.owner_id
    assert digest_msg.parse_mode == "HTML"
    assert "OpenAI Agents Kit" in digest_msg.text
    assert '<a href="https://openai.com/news/agents-kit">Manba</a>' in digest_msg.text
    assert "@Jumanazarov_Coder" in digest_msg.text

    await send_cmd("/github_preview")
    gh_msg = [r for r in session.requests if isinstance(r, SendMessage)][-1]
    assert gh_msg.chat_id == settings.owner_id
    assert gh_msg.parse_mode == "HTML"
    assert "browser-use/browser-use" in gh_msg.text

    # 5. Inline callbacks: show_queue, show_stats, next_now_confirm + cancel + exec
    await send_cb("show_queue")
    queue_msg = [r for r in session.requests if isinstance(r, SendMessage)][-1]
    assert "#30" in queue_msg.text

    await send_cb("show_stats")
    stats_msg = [r for r in session.requests if isinstance(r, SendMessage)][-1]
    assert "Statistika" in stats_msg.text or "statistika" in stats_msg.text.lower()

    await send_cmd("/next_now")
    confirm_msg = [r for r in session.requests if isinstance(r, SendMessage)][-1]
    assert "rostdan ham" in confirm_msg.text.lower()
    confirm_cbs = [b.callback_data for row in confirm_msg.reply_markup.inline_keyboard for b in row]
    assert confirm_cbs == ["next_now_exec", "next_now_cancel"]

    await send_cb("next_now_cancel")
    assert any(
        isinstance(r, EditMessageText) and "bekor qilindi" in r.text.lower()
        for r in session.requests
    )

    # Confirming next_now_exec publishes to channel
    before_exec = len(session.requests)
    await send_cb("next_now_exec")
    published = [
        r
        for r in session.requests[before_exec:]
        if (isinstance(r, (SendMessage, SendPhoto)) and str(r.chat_id) == "@Jumanazarov_Coder")
    ]
    assert len(published) == 1
    assert any(
        isinstance(r, EditMessageText) and "muvaffaqiyatli" in r.text.lower()
        for r in session.requests[before_exec:]
    )
