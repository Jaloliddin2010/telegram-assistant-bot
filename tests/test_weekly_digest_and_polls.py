"""Tests for Weekly AI Engineering Digest (Sun 21:00) and Telegram Polls/Quizzes (Wed/Sat 19:00)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage, SendPoll, TelegramMethod
from aiogram.types import Chat, Message, Poll, PollOption, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.html_formatter import (
    DIGEST_HASHTAGS,
    DIGEST_RECOMMENDED_MAX_CHARS,
    SPECIAL_FOOTER_HTML,
    TELEGRAM_MESSAGE_LIMIT,
    check_new_uzbek_alphabet_issues,
    count_emojis,
    enforce_telegram_length_limit,
    validate_weekly_digest_html,
)
from assistant.news_fetcher import (
    DIGEST_CATEGORIES,
    NEWS_SOURCES,
    CategoryFetchResult,
    NewsItem,
    WeeklyDigestReport,
    build_digest_fallback_html,
    fetch_weekly_ai_news,
    select_top_news_items,
)
from assistant.polls import (
    POLL_EXPLANATION_LIMIT,
    POLL_OPTION_LIMIT,
    POLL_QUESTION_LIMIT,
    QUIZ_BANK,
    REGULAR_POLL_BANK,
    PollItem,
    validate_poll_item,
)
from assistant.prompts import build_weekly_digest_prompt
from assistant.scheduler import DailyChannelScheduler
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


class PollRecordingSession(RecordingSession):
    """Extends RecordingSession to handle SendPoll and EditMessageText cleanly."""

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: Optional[int] = None,
    ) -> Any:
        if isinstance(method, SendPoll):
            self.requests.append(method)
            self.next_message_id += 1
            poll_obj = Poll(
                id=f"poll_{self.next_message_id}",
                question=method.question,
                options=[
                    PollOption(persistent_id=f"opt_{idx}", text=str(o), voter_count=0)
                    for idx, o in enumerate(method.options)
                ],
                total_voter_count=0,
                is_closed=False,
                is_anonymous=True if method.is_anonymous is None else bool(method.is_anonymous),
                type=method.type or "regular",
                allows_multiple_answers=False,
                allows_revoting=False,
                members_only=False,
                correct_option_id=method.correct_option_id,
                explanation=method.explanation,
            )
            return Message(
                message_id=self.next_message_id,
                date=datetime.now(),
                chat=Chat(id=method.chat_id, type="channel", username="Jumanazarov_Coder"),
                poll=poll_obj,
            )
        if isinstance(method, EditMessageText):
            self.requests.append(method)
            return Message(
                message_id=method.message_id or 1,
                date=datetime.now(),
                chat=Chat(id=method.chat_id or 1, type="private"),
                text=method.text,
            )
        return await super().make_request(bot, method, timeout=timeout)


def _make_sample_rss(now_utc: datetime) -> str:
    recent = (now_utc - timedelta(days=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    stale = (now_utc - timedelta(days=20)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Sample AI Blog</title>
        <item>
          <title>New Agent Orchestration Release</title>
          <link>https://example.com/recent-agent</link>
          <description>Added graph checkpoint retries and tracing.</description>
          <pubDate>{recent}</pubDate>
        </item>
        <item>
          <title>Very Old Archive Article</title>
          <link>https://example.com/stale</link>
          <description>Should be filtered out by 7-day window.</description>
          <pubDate>{stale}</pubDate>
        </item>
      </channel>
    </rss>"""


def _make_sample_atom(now_utc: datetime) -> str:
    recent = (now_utc - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>vLLM Feed</title>
      <entry>
        <title>Faster KV Cache Prefix Sharing</title>
        <link href="https://blog.vllm.ai/prefix-sharing" />
        <summary>Lower latency for long context serving.</summary>
        <updated>{recent}</updated>
      </entry>
    </feed>"""


def test_seven_categories_and_fourteen_primary_sources():
    assert len(DIGEST_CATEGORIES) == 7
    assert len(NEWS_SOURCES) == 14

    cat_keys = {c.key for c in DIGEST_CATEGORIES}
    assert cat_keys == {"models", "agents", "rag", "mcp_tools", "inference", "open_weight", "dev_tools"}

    counts = {k: 0 for k in cat_keys}
    for src in NEWS_SOURCES:
        counts[src.category] += 1
    assert all(cnt == 2 for cnt in counts.values()), counts

    names = " | ".join(s.name for s in NEWS_SOURCES)
    for expected in (
        "Artificial Analysis Leaderboard",
        "LMSYS Chatbot Arena",
        "LangChain Blog",
        "LlamaIndex Blog",
        "Qdrant Blog",
        "Weaviate Blog",
        "Model Context Protocol",
        "Composio Blog",
        "vLLM Blog",
        "Artificial Analysis — Cost & Speed",
        "Hugging Face Trending Models",
        "Ollama Library",
        "Cursor Changelog",
        "Latent Space",
    ):
        assert expected in names


@pytest.mark.asyncio
async def test_news_fetcher_filters_recent_and_handles_failures_gracefully():
    now_utc = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    rss_xml = _make_sample_rss(now_utc)
    atom_xml = _make_sample_atom(now_utc)
    hf_models_json = json.dumps([
        {
            "id": "Qwen/Qwen3-Coder-Test",
            "likes": 450,
            "downloads": 12000,
            "pipeline_tag": "text-generation",
            "lastModified": (now_utc - timedelta(days=3)).isoformat(),
        }
    ])
    hf_space_json = json.dumps({
        "id": "lmarena-ai/chatbot-arena-leaderboard",
        "likes": 8900,
        "lastModified": (now_utc - timedelta(days=1)).isoformat(),
    })

    async def fake_fetcher(url: str, timeout: float) -> Tuple[int, str, str]:
        if "langchain" in url:
            return 200, rss_xml, "application/rss+xml"
        if "vllm.ai" in url:
            return 200, atom_xml, "application/atom+xml"
        if "api/models" in url:
            return 200, hf_models_json, "application/json"
        if "api/spaces" in url:
            return 200, hf_space_json, "application/json"
        if "ollama.com" in url:
            return 200, "<html><head><title>Ollama Library</title></head><body><h2>Open Models Directory</h2></body></html>", "text/html"
        if "qdrant" in url or "weaviate" in url:
            raise TimeoutError("simulated timeout")
        return 503, "", "text/plain"

    report = await fetch_weekly_ai_news(days=7, url_fetcher=fake_fetcher, now_dt=now_utc)
    assert report.total_sources == 14
    assert report.ok_sources == 5
    assert report.total_items == 5

    all_titles = [item.title for cat in report.categories for item in cat.items]
    assert "New Agent Orchestration Release" in all_titles
    assert "Very Old Archive Article" not in all_titles
    assert "Faster KV Cache Prefix Sharing" in all_titles
    assert "Qwen/Qwen3-Coder-Test" in all_titles

    rag_cat = next(c for c in report.categories if c.category.key == "rag")
    assert len(rag_cat.items) == 0
    assert len(rag_cat.errors) == 2

    ctx = report.to_prompt_context()
    assert "4–5 ta sara yangilik" in ctx.lower()
    assert "5/14" in ctx

    fallback_html = build_digest_fallback_html(1, report)
    ok, validated, issues = validate_weekly_digest_html(fallback_html, digest_number=1)
    assert ok is True, f"Fallback validation failed: {issues}"
    assert len(validated) <= DIGEST_RECOMMENDED_MAX_CHARS
    assert len(validated) <= TELEGRAM_MESSAGE_LIMIT
    assert "AI Dayjest #01" in validated
    assert '<pre><code class="language-python">' in validated
    assert count_emojis(validated) >= 5
    assert check_new_uzbek_alphabet_issues(validated) == []
    assert "#ai_digest" in validated
    assert SPECIAL_FOOTER_HTML in validated


@pytest.mark.asyncio
async def test_news_fetcher_all_offline_builds_honest_digest():
    async def offline_fetcher(url: str, timeout: float) -> Tuple[int, str, str]:
        raise ConnectionError("network down")

    report = await fetch_weekly_ai_news(days=7, url_fetcher=offline_fetcher)
    assert report.ok_sources == 0
    assert report.total_items == 0
    html_out = build_digest_fallback_html(3, report)
    ok, validated, issues = validate_weekly_digest_html(html_out, digest_number=3)
    assert ok is True, issues
    assert "AI Dayjest #03" in validated
    assert "tasdiqlangan yangi yozuv olinmadi" in validated
    assert len(validated) <= DIGEST_RECOMMENDED_MAX_CHARS
    assert len(validated) <= TELEGRAM_MESSAGE_LIMIT


def test_digest_selects_top_five_diverse_items_and_enforces_concise_budget():
    now_utc = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    categories_data = []
    for c_idx, cat in enumerate(DIGEST_CATEGORIES):
        items = [
            NewsItem(
                category=cat.key,
                source_name=f"Source {cat.key}",
                title=f"Item {cat.key} #{j}",
                url=f"https://example.com/{cat.key}/{j}",
                summary=f"Short technical fact {j} for {cat.key}.",
                published_at=now_utc - timedelta(days=j, hours=c_idx),
                is_snapshot=(j == 3),
            )
            for j in range(1, 4)
        ]
        categories_data.append(CategoryFetchResult(category=cat, items=items, sources_checked=2, sources_ok=2))

    big_report = WeeklyDigestReport(
        fetched_at=now_utc,
        days=7,
        categories=categories_data,
        total_sources=14,
        ok_sources=14,
    )
    assert big_report.total_items == 21

    top5 = select_top_news_items(big_report, limit=5)
    assert len(top5) == 5
    # All 5 should come from 5 distinct categories, preferring newest dated items
    assert len({item.category for item in top5}) == 5
    assert all(not item.is_snapshot for item in top5)

    prompt_ctx = big_report.to_prompt_context()
    assert "4–5 ta sara yangilik" in prompt_ctx

    compact_html = build_digest_fallback_html(1, big_report)
    ok, validated, issues = validate_weekly_digest_html(compact_html, digest_number=1)
    assert ok is True, f"Compact fallback failed validation: {issues}"
    assert len(validated) <= DIGEST_RECOMMENDED_MAX_CHARS
    assert len(validated) <= TELEGRAM_MESSAGE_LIMIT
    assert "AI Dayjest #01" in validated
    assert '<pre><code class="language-python">' in validated
    assert count_emojis(validated) >= 5
    assert check_new_uzbek_alphabet_issues(validated) == []
    # Only top 5 items included, not all 21
    shown_markers = sum(1 for cat in DIGEST_CATEGORIES for j in range(1, 4) if f"Item {cat.key} #{j}" in validated)
    assert 4 <= shown_markers <= 5


def test_digest_4096_limit_and_2200_recommended_cap_and_prompt_rules():
    # 1. Verbose draft between 2200 and 4096 chars is rejected by recommended cap
    verbose_bullets = "\n".join(
        f"— ⚙️ {i}-band: real manba asosida uzunroq texnik tahlil va qöşimça şarh {i}."
        for i in range(1, 35)
    )
    verbose_post = (
        "🔥 <b>AI Dayjest #01: Uzun sinov</b>\n\n"
        f"{verbose_bullets}\n\n"
        "💻 <b>Kod misoli:</b>\n"
        '<pre><code class="language-python">def check_limit(text: str) -> bool:\n'
        "    limit = 2200\n"
        "    return len(text) <= limit\n"
        'print(check_limit("ok"))</code></pre>\n\n'
        "📌 Xulosa: qisqa bölsin! 👇\n\n"
        f"{DIGEST_HASHTAGS}\n\n"
        f"{SPECIAL_FOOTER_HTML}"
    )
    assert DIGEST_RECOMMENDED_MAX_CHARS < len(verbose_post) < TELEGRAM_MESSAGE_LIMIT
    ok_verbose, _, iss_verbose = validate_weekly_digest_html(verbose_post, digest_number=1)
    assert ok_verbose is False
    assert any(str(DIGEST_RECOMMENDED_MAX_CHARS) in i for i in iss_verbose)

    # 2. Oversized >4096 draft still compacts cleanly to <= 4096 hard Telegram limit
    huge_bullets = "\n".join(
        f"— ⚙️ {i}-band: real manba asosida texnik xulosa va muhandislik tavsiyasi, "
        f"qisqa va aniq natija bilan tahlil qilingan qism {i} hamda qöşimça izohlar."
        for i in range(1, 70)
    )
    oversized = (
        "🔥 <b>AI Dayjest #01: Katta sinov</b>\n\n"
        "🧠 <b>Yangi modellar</b>\n"
        f"{huge_bullets}\n\n"
        "💻 <b>Kod misoli:</b>\n"
        '<pre><code class="language-python">def check_limit(text: str) -> bool:\n'
        "    limit = 4096\n"
        "    return len(text) <= limit\n"
        'print(check_limit("ok"))</code></pre>\n\n'
        "📌 Yakuniy fikr: ixçam dayjest! 👇\n\n"
        f"{DIGEST_HASHTAGS}\n\n"
        f"{SPECIAL_FOOTER_HTML}"
    )
    assert len(oversized) > TELEGRAM_MESSAGE_LIMIT
    compacted = enforce_telegram_length_limit(oversized, max_chars=TELEGRAM_MESSAGE_LIMIT)
    assert len(compacted) <= TELEGRAM_MESSAGE_LIMIT
    assert '<pre><code class="language-python">' in compacted
    assert "#ai_digest" in compacted
    assert "@ltzz_999" in compacted

    ok_hard, validated_hard, issues_hard = validate_weekly_digest_html(
        oversized,
        digest_number=1,
        max_chars=TELEGRAM_MESSAGE_LIMIT,
        recommended_max_chars=TELEGRAM_MESSAGE_LIMIT,
    )
    assert ok_hard is True, issues_hard
    assert len(validated_hard) <= TELEGRAM_MESSAGE_LIMIT

    sys_p, usr_p = build_weekly_digest_prompt("Profil", 2, "Manba konteksti")
    assert "AI Dayjest #02" in sys_p
    assert "4–5 ta sara yangilik" in sys_p
    assert "1200–1800" in sys_p
    assert "2200" in sys_p
    assert "Ö ö" in sys_p
    assert "Manba konteksti" in usr_p


def test_all_curated_quizzes_and_polls_pass_validation_and_new_uzbek_alphabet():
    assert len(QUIZ_BANK) >= 8
    assert len(REGULAR_POLL_BANK) >= 5

    for item in QUIZ_BANK:
        ok, issues = validate_poll_item(item)
        assert ok is True, f"Quiz {item.poll_key} failed: {issues}"
        assert item.poll_type == "quiz"
        assert len(item.options) == 4
        assert item.correct_option_id in (0, 1, 2, 3)
        assert item.explanation is not None and len(item.explanation) <= POLL_EXPLANATION_LIMIT
        assert len(item.question) <= POLL_QUESTION_LIMIT
        assert all(len(o) <= POLL_OPTION_LIMIT for o in item.options)

    for item in REGULAR_POLL_BANK:
        ok, issues = validate_poll_item(item)
        assert ok is True, f"Poll {item.poll_key} failed: {issues}"
        assert item.poll_type == "regular"
        assert len(item.options) == 4
        assert len(item.question) <= POLL_QUESTION_LIMIT
        assert all(len(o) <= POLL_OPTION_LIMIT for o in item.options)

    bad_quiz = PollItem(
        poll_key="bad_quiz",
        poll_type="quiz",
        question="Bu yerda o‘zbekcha eski sh va ch bor",
        options=("A", "B", "C", "D"),
        correct_option_id=5,
        explanation="x" * 220,
    )
    ok_bad, iss_bad = validate_poll_item(bad_quiz)
    assert ok_bad is False
    assert any("correct_option_id" in i for i in iss_bad)
    assert any("explanation" in i for i in iss_bad)
    assert any("o‘/g‘" in i or "sh/ch" in i for i in iss_bad)


@pytest.mark.asyncio
async def test_digest_autoincrement_and_poll_non_repetition(tmp_path: Path):
    db = ContentQueueDB(db_path=tmp_path / "digest_poll.db")
    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 500
    sent_msg.chat.username = "Jumanazarov_Coder"
    bot.send_message = AsyncMock(return_value=sent_msg)

    poll_sent_msg = MagicMock()
    poll_sent_msg.message_id = 600
    poll_sent_msg.chat.username = "Jumanazarov_Coder"
    poll_sent_msg.poll.id = "tg_poll_1"
    bot.send_poll = AsyncMock(return_value=poll_sent_msg)

    async def offline_fetcher(url: str, timeout: float) -> Tuple[int, str, str]:
        return 503, "", "text/plain"

    async def fake_news() -> Any:
        return await fetch_weekly_ai_news(days=7, url_fetcher=offline_fetcher)

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_weekly_digest = AsyncMock(return_value="bad draft")

    scheduler = DailyChannelScheduler(
        bot=bot,
        assistant=assistant,
        owner_id=5405236345,
        db=db,
        news_fetcher=fake_news,
    )

    # Dry run must NOT increment digest number
    ok_dry, _, data_dry = await scheduler.publish_weekly_digest(dry_run=True, use_ai=False)
    assert ok_dry is True
    assert data_dry["digest_number"] == 1
    assert db.get_next_digest_number() == 1
    bot.send_message.assert_not_called()

    # First real publish -> #01 (uses grounded fallback since AI draft was invalid)
    ok1, _, data1 = await scheduler.publish_weekly_digest(dry_run=False, use_ai=True)
    assert ok1 is True
    assert data1["digest_number"] == 1
    assert data1["source_mode"] == "fallback"
    assert db.get_next_digest_number() == 2

    # Second real publish -> #02
    ok2, _, data2 = await scheduler.publish_weekly_digest(dry_run=False, use_ai=False)
    assert ok2 is True
    assert data2["digest_number"] == 2
    assert db.get_next_digest_number() == 3
    assert len(db.get_weekly_digests()) == 2

    # Failed publish does NOT consume #03
    bot.send_message = AsyncMock(side_effect=RuntimeError("telegram down"))
    ok_fail, _, _ = await scheduler.publish_weekly_digest(dry_run=False, use_ai=False)
    assert ok_fail is False
    assert db.get_next_digest_number() == 3

    # Restore send_message for owner notification after send_poll
    bot.send_message = AsyncMock(return_value=sent_msg)

    # Quiz non-repetition
    ok_q1, _, q1 = await scheduler.publish_next_poll("quiz")
    ok_q2, _, q2 = await scheduler.publish_next_poll("quiz")
    assert ok_q1 is True and ok_q2 is True
    assert q1["poll_key"] != q2["poll_key"]
    assert q1["question"] != q2["question"]
    assert bot.send_poll.call_args_list[0].kwargs["type"] == "quiz"
    assert bot.send_poll.call_args_list[0].kwargs["is_anonymous"] is True
    assert bot.send_poll.call_args_list[0].kwargs["correct_option_id"] in (0, 1, 2, 3)

    # Regular poll non-repetition
    ok_p1, _, p1 = await scheduler.publish_next_poll("regular")
    ok_p2, _, p2 = await scheduler.publish_next_poll("regular")
    assert ok_p1 is True and ok_p2 is True
    assert p1["poll_key"] != p2["poll_key"]
    reg_kwargs = bot.send_poll.call_args_list[2].kwargs
    assert reg_kwargs["type"] == "regular"
    assert "correct_option_id" not in reg_kwargs
    assert "explanation" not in reg_kwargs

    # DB duplicate guard blocks re-inserting same poll_key or identical question
    assert db.record_sent_poll(
        poll_key=q1["poll_key"],
        poll_type="quiz",
        question="Boshqa savol",
        options=["1", "2", "3", "4"],
    ) is False
    assert db.record_sent_poll(
        poll_key="brand_new_key",
        poll_type="quiz",
        question=q1["question"],
        options=["1", "2", "3", "4"],
    ) is False


@pytest.mark.asyncio
async def test_scheduler_registers_all_five_jobs_and_preserves_existing_progress(tmp_path: Path):
    db_file = tmp_path / "all_jobs.db"
    ContentQueueDB(db_path=db_file)
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "UPDATE content_queue SET status = 'published', published_at = '2026-12-13 20:00:00' "
            "WHERE day_number <= 16"
        )
        conn.execute(
            "UPDATE scheduled_special_posts SET is_sent = 1, is_generated = 1, status = 'sent' "
            "WHERE target_date = '2026-12-10'"
        )
        conn.commit()

    db = ContentQueueDB(db_path=db_file)
    assert db.get_next_pending()["day_number"] == 17
    assert db.get_special_post_by_date("2026-12-10")["is_sent"] == 1

    scheduler = DailyChannelScheduler(
        bot=MagicMock(),
        assistant=MagicMock(),
        owner_id=5405236345,
        db=db,
    )
    scheduler.start()
    try:
        jobs = {job.id: job for job in scheduler.scheduler.get_jobs()}
        assert set(jobs.keys()) == {
            "daily_channel_post_2000",
            "december_special_post_2300",
            "weekly_ai_news_digest",
            "weekly_quiz_wednesday_1900",
            "weekly_poll_saturday_1900",
            "weekly_github_repo_spotlight",
            "auto_db_backup_2330",
        }
        f_daily = {f.name: str(f) for f in jobs["daily_channel_post_2000"].trigger.fields}
        f_spec = {f.name: str(f) for f in jobs["december_special_post_2300"].trigger.fields}
        f_digest = {f.name: str(f) for f in jobs["weekly_ai_news_digest"].trigger.fields}
        f_quiz = {f.name: str(f) for f in jobs["weekly_quiz_wednesday_1900"].trigger.fields}
        f_poll = {f.name: str(f) for f in jobs["weekly_poll_saturday_1900"].trigger.fields}
        f_repo = {f.name: str(f) for f in jobs["weekly_github_repo_spotlight"].trigger.fields}
        f_bak = {f.name: str(f) for f in jobs["auto_db_backup_2330"].trigger.fields}

        assert f_daily["hour"] == "20" and f_daily["minute"] == "0"
        assert f_spec["hour"] == "23" and f_spec["minute"] == "0"
        assert f_digest["day_of_week"] == "sun" and f_digest["hour"] == "21" and f_digest["minute"] == "0"
        assert f_quiz["day_of_week"] == "wed" and f_quiz["hour"] == "19" and f_quiz["minute"] == "0"
        assert f_poll["day_of_week"] == "sat" and f_poll["hour"] == "19" and f_poll["minute"] == "0"
        assert f_repo["day_of_week"] == "fri" and f_repo["hour"] == "19" and f_repo["minute"] == "0"
        assert f_bak["day_of_week"] == "mon,wed,fri,sun" and f_bak["hour"] == "23" and f_bak["minute"] == "30"
    finally:
        scheduler.shutdown()


@pytest.mark.asyncio
async def test_admin_commands_and_stranger_protection_for_digest_and_polls(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
        channel_id="-1002343989996",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    db = ContentQueueDB(db_path=tmp_path / "router_polls.db")
    session = PollRecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator(responses=["invalid digest"]))

    async def offline_fetcher(url: str, timeout: float) -> Tuple[int, str, str]:
        return 503, "", "text/plain"

    async def fake_news() -> Any:
        return await fetch_weekly_ai_news(days=7, url_fetcher=offline_fetcher)

    scheduler = DailyChannelScheduler(
        bot=bot,
        assistant=assistant,
        owner_id=settings.owner_id,
        db=db,
        news_fetcher=fake_news,
    )
    dp = Dispatcher()
    dp.include_router(build_router(assistant, scheduler=scheduler, queue_db=db))

    owner_user = User(id=settings.owner_id, is_bot=False, first_name="Jaloliddin")
    owner_chat = Chat(id=settings.owner_id, type="private")
    stranger = User(id=99999999, is_bot=False, first_name="Stranger")
    stranger_chat = Chat(id=99999999, type="private")

    async def send_cmd(update_id: int, user: User, chat: Chat, text: str) -> None:
        await dp.feed_update(
            bot,
            Update(
                update_id=update_id,
                message=Message(
                    message_id=100 + update_id,
                    date=datetime.now(),
                    chat=chat,
                    from_user=user,
                    text=text,
                ),
            ),
        )

    # Stranger blocked silently
    await send_cmd(1, stranger, stranger_chat, "/digest_now")
    await send_cmd(2, stranger, stranger_chat, "/quiz_now")
    await send_cmd(3, stranger, stranger_chat, "/poll_now")
    assert len(session.requests) == 0

    # Owner /digest_preview does NOT send to channel or increment DB
    await send_cmd(4, owner_user, owner_chat, "/digest_preview")
    assert db.get_next_digest_number() == 1
    assert not any(
        isinstance(r, SendMessage) and str(r.chat_id) == "-1002343989996"
        for r in session.requests
    )

    # Owner /digest_now publishes #01 to channel
    await send_cmd(5, owner_user, owner_chat, "/digest_now")
    assert db.get_next_digest_number() == 2
    assert any(
        isinstance(r, SendMessage) and str(r.chat_id) == "-1002343989996" and "AI Dayjest #01" in r.text
        for r in session.requests
    )

    # Owner /poll_preview shows both quiz & regular poll
    before_count = len(session.requests)
    await send_cmd(6, owner_user, owner_chat, "/poll_preview")
    preview_texts = [
        r.text for r in session.requests[before_count:] if isinstance(r, SendMessage)
    ]
    assert any("Quiz Preview" in t for t in preview_texts)
    assert any("Jamoa Sörovnomasi Preview" in t for t in preview_texts)

    # Owner /quiz_now and /poll_now send actual SendPoll calls to channel
    await send_cmd(7, owner_user, owner_chat, "/quiz_now")
    await send_cmd(8, owner_user, owner_chat, "/poll_now")
    polls_sent = [r for r in session.requests if isinstance(r, SendPoll)]
    assert len(polls_sent) == 2
    assert polls_sent[0].type == "quiz" and str(polls_sent[0].chat_id) == "-1002343989996"
    assert polls_sent[1].type == "regular" and str(polls_sent[1].chat_id) == "-1002343989996"
    assert len(db.get_channel_polls("quiz")) == 1
    assert len(db.get_channel_polls("regular")) == 1


def test_legacy_backup_without_digest_and_poll_tables_still_restores(tmp_path: Path):
    legacy_db_path = tmp_path / "legacy_only_two_tables.db"
    ContentQueueDB(db_path=legacy_db_path)
    with sqlite3.connect(legacy_db_path) as conn:
        conn.execute("DROP TABLE IF EXISTS weekly_digests")
        conn.execute("DROP TABLE IF EXISTS channel_polls")
        conn.execute("UPDATE content_queue SET status = 'published' WHERE day_number <= 16")
        conn.commit()

    target_db = ContentQueueDB(db_path=tmp_path / "target.db")
    stats = target_db.validate_sqlite_backup_file(legacy_db_path)
    assert stats["cq_published"] == 16
    assert stats["wd_published"] == 0
    assert stats["cp_total"] == 0

    result = target_db.restore_from_backup(legacy_db_path)
    assert result["stats"]["cq_published"] == 16
    assert target_db.get_next_digest_number() == 1
    assert target_db.get_channel_polls() == []
