"""Tests for Friday 19:00 '1 daqiqalik GitHub topilmasi' and Saturday poll winner tracking."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Tuple
from unittest.mock import MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage, SendPoll
from aiogram.types import Chat, Message, Poll, PollOption, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import ALLOWED_UPDATES, build_router
from assistant.html_formatter import (
    REPO_HASHTAGS,
    SPECIAL_FOOTER_HTML,
    check_new_uzbek_alphabet_issues,
    count_emojis,
    extract_code_blocks,
    validate_repo_spotlight_html,
)
from assistant.news_fetcher import fetch_weekly_ai_news
from assistant.polls import format_poll_results_html
from assistant.repo_spotlight import (
    CURATED_REPOS,
    format_repo_spotlight_html,
    select_next_repo_spotlight,
)
from assistant.scheduler import DailyChannelScheduler
from assistant.service import Assistant
from tests.conftest import FakeGenerator
from tests.test_weekly_digest_and_polls import PollRecordingSession


def test_allowed_updates_includes_poll():
    assert "poll" in ALLOWED_UPDATES


def test_all_curated_repos_validate_and_python_compiles():
    assert len(CURATED_REPOS) >= 8
    seen = set()
    for repo in CURATED_REPOS:
        assert repo.repo_full_name.lower() not in seen
        seen.add(repo.repo_full_name.lower())

        html_out = format_repo_spotlight_html(repo)
        ok, validated, issues = validate_repo_spotlight_html(html_out)
        assert ok is True, f"{repo.repo_full_name} failed: {issues}"
        assert "1 daqiqalik GitHub topilmasi" in validated
        assert repo.url in validated
        assert REPO_HASHTAGS in validated
        assert SPECIAL_FOOTER_HTML in validated
        assert count_emojis(validated) >= 5
        assert check_new_uzbek_alphabet_issues(validated) == []

        bash_blocks = extract_code_blocks(validated, language="bash")
        py_blocks = extract_code_blocks(validated, language="python")
        assert bash_blocks and bash_blocks[0][1].startswith("pip install ")
        assert py_blocks
        compile(py_blocks[0][1], f"<{repo.repo_full_name}>", "exec")


@pytest.mark.asyncio
async def test_select_next_repo_github_api_and_fallback_and_dedup():
    api_payload = json.dumps({
        "items": [
            {
                "full_name": "encode/httpx",
                "stargazers_count": 14000,
                "description": "A next generation HTTP client for Python.",
            },
            {
                "full_name": "example-org/cool-llm-tool",
                "stargazers_count": 1200,
                "description": "Fast evaluation harness for prompts.",
            },
        ]
    })

    async def ok_fetcher(url: str, timeout: float) -> Tuple[int, str]:
        return 200, api_payload

    # 1. Picks curated match from API with real stars
    first = await select_next_repo_spotlight(set(), use_github_api=True, url_fetcher=ok_fetcher)
    assert first is not None
    assert first.repo_full_name == "encode/httpx"
    assert first.stars == 14000
    assert first.source_mode == "github_api"

    # 2. After encode/httpx is sent, picks real non-curated repo with safe git+https pip install
    second = await select_next_repo_spotlight(
        {"encode/httpx"},
        use_github_api=True,
        url_fetcher=ok_fetcher,
    )
    assert second is not None
    assert second.repo_full_name == "example-org/cool-llm-tool"
    assert second.install_cmd == "pip install git+https://github.com/example-org/cool-llm-tool.git"
    html_second = format_repo_spotlight_html(second)
    ok_s, _, iss_s = validate_repo_spotlight_html(html_second)
    assert ok_s is True, iss_s
    assert "1,200" in html_second

    # 3. API failure falls back safely to curated bank without crashing
    async def rate_limited(url: str, timeout: float) -> Tuple[int, str]:
        return 403, '{"message":"rate limit"}'

    fallback = await select_next_repo_spotlight(
        {"pydantic/pydantic"},
        use_github_api=True,
        url_fetcher=rate_limited,
    )
    assert fallback is not None
    assert fallback.source_mode == "curated"
    assert fallback.repo_full_name != "pydantic/pydantic"


def test_legacy_db_upgrades_with_repo_spotlights_and_poll_vote_columns(tmp_path: Path):
    db_file = tmp_path / "upgrade_test.db"
    # Simulate an older schema before repo_spotlights and channel_polls vote columns
    with sqlite3.connect(db_file) as conn:
        conn.execute("""
            CREATE TABLE content_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day_number INTEGER UNIQUE NOT NULL,
                category TEXT NOT NULL,
                topic TEXT NOT NULL,
                content_html TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                scheduled_time TEXT DEFAULT '20:00',
                published_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                error_message TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE scheduled_special_posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_date TEXT UNIQUE NOT NULL,
                scheduled_time TEXT NOT NULL DEFAULT '23:00',
                post_type TEXT NOT NULL,
                topic TEXT NOT NULL,
                draft_html TEXT,
                fallback_html TEXT NOT NULL,
                is_generated INTEGER NOT NULL DEFAULT 0,
                is_sent INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                generated_at TEXT,
                sent_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                error_message TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE channel_polls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                poll_key TEXT UNIQUE NOT NULL,
                poll_type TEXT NOT NULL,
                question TEXT NOT NULL,
                options_json TEXT NOT NULL,
                correct_option_id INTEGER,
                explanation TEXT,
                telegram_poll_id TEXT,
                message_id INTEGER,
                channel_id TEXT,
                sent_at TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.commit()

    db = ContentQueueDB(db_path=db_file)
    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE content_queue SET status = 'published' WHERE day_number <= 16")
        conn.execute("UPDATE scheduled_special_posts SET is_sent = 1, status = 'sent' WHERE target_date = '2026-12-10'")
        conn.commit()

    upgraded = ContentQueueDB(db_path=db_file)
    assert upgraded.get_next_pending()["day_number"] == 17
    assert upgraded.get_special_post_by_date("2026-12-10")["is_sent"] == 1
    assert upgraded.get_repo_spotlights() == []
    with sqlite3.connect(db_file) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(channel_polls);").fetchall()}
    assert {"votes_json", "total_voters", "updated_at"}.issubset(cols)


@pytest.mark.asyncio
async def test_scheduler_registers_all_six_jobs_including_friday_repo(tmp_path: Path):
    db = ContentQueueDB(db_path=tmp_path / "six_jobs.db")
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
            "daily_media_news_0900",
            "daily_media_news_1400",
            "portfolio_idea_tue_thu_1830",
        }
        f_repo = {f.name: str(f) for f in jobs["weekly_github_repo_spotlight"].trigger.fields}
        f_bak = {f.name: str(f) for f in jobs["auto_db_backup_2330"].trigger.fields}
        assert f_repo["day_of_week"] == "fri" and f_repo["hour"] == "19" and f_repo["minute"] == "0"
        assert f_bak["day_of_week"] == "mon,wed,fri,sun" and f_bak["hour"] == "23" and f_bak["minute"] == "30"
    finally:
        scheduler.shutdown()


@pytest.mark.asyncio
async def test_repo_commands_poll_update_handler_results_and_sunday_winner(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
        channel_id="-1002343989996",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    db = ContentQueueDB(db_path=tmp_path / "e2e.db")
    session = PollRecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator(responses=["invalid"]))

    async def offline_news_fetcher() -> Any:
        async def fail(url: str, timeout: float) -> Tuple[int, str, str]:
            return 503, "", "text/plain"
        return await fetch_weekly_ai_news(days=7, url_fetcher=fail)

    async def offline_repo_fetcher(url: str, timeout: float) -> Tuple[int, str]:
        return 503, ""

    scheduler = DailyChannelScheduler(
        bot=bot,
        assistant=assistant,
        owner_id=settings.owner_id,
        db=db,
        news_fetcher=offline_news_fetcher,
        repo_fetcher=offline_repo_fetcher,
    )
    dp = Dispatcher()
    dp.include_router(build_router(assistant, scheduler=scheduler, queue_db=db))

    owner_user = User(id=settings.owner_id, is_bot=False, first_name="Jaloliddin")
    owner_chat = Chat(id=settings.owner_id, type="private")
    stranger = User(id=88888888, is_bot=False, first_name="Stranger")
    stranger_chat = Chat(id=88888888, type="private")

    async def send_cmd(update_id: int, user: User, chat: Chat, text: str) -> None:
        await dp.feed_update(
            bot,
            Update(
                update_id=update_id,
                message=Message(
                    message_id=200 + update_id,
                    date=datetime.now(),
                    chat=chat,
                    from_user=user,
                    text=text,
                ),
            ),
        )

    # 1. Stranger blocked silently
    await send_cmd(1, stranger, stranger_chat, "/repo_preview")
    await send_cmd(2, stranger, stranger_chat, "/repo_now")
    await send_cmd(3, stranger, stranger_chat, "/poll_results")
    assert len(session.requests) == 0

    # 2. Owner /repo_preview does NOT send to channel or record DB
    await send_cmd(4, owner_user, owner_chat, "/repo_preview")
    assert db.get_repo_spotlights() == []
    assert not any(
        isinstance(r, SendMessage) and str(r.chat_id) == "-1002343989996"
        for r in session.requests
    )

    # 3. Owner /repo_now publishes pydantic/pydantic and deduplicates next call
    await send_cmd(5, owner_user, owner_chat, "/repo_now")
    await send_cmd(6, owner_user, owner_chat, "/repo_now")
    sent_repos = db.get_repo_spotlights()
    assert len(sent_repos) == 2
    assert sent_repos[0]["repo_full_name"] != sent_repos[1]["repo_full_name"]
    assert db.record_sent_repo(
        repo_full_name=sent_repos[0]["repo_full_name"],
        url=sent_repos[0]["url"],
        install_cmd=sent_repos[0]["install_cmd"],
    ) is False

    # 4. Owner /poll_now sends Saturday poll, then Telegram poll update arrives via @router.poll()
    await send_cmd(7, owner_user, owner_chat, "/poll_now")
    poll_req = [r for r in session.requests if isinstance(r, SendPoll)][0]
    stored_poll = db.get_latest_regular_poll()
    assert stored_poll is not None
    tg_poll_id = stored_poll["telegram_poll_id"]

    # Simulate live vote update from Telegram
    vote_counts = [3, 12, 4, 1]  # total 20; index 1 wins with 60.0%
    poll_update = Update(
        update_id=8,
        poll=Poll(
            id=tg_poll_id,
            question=poll_req.question,
            options=[
                PollOption(persistent_id=f"p_{i}", text=str(opt), voter_count=vote_counts[i])
                for i, opt in enumerate(poll_req.options)
            ],
            total_voter_count=20,
            is_closed=False,
            is_anonymous=True,
            type="regular",
            allows_multiple_answers=False,
            allows_revoting=False,
            members_only=False,
        ),
    )
    await dp.feed_update(bot, poll_update)

    # 5. Owner /poll_results displays winner, count, and exact percentage
    before_res = len(session.requests)
    await send_cmd(9, owner_user, owner_chat, "/poll_results")
    res_msg = [r.text for r in session.requests[before_res:] if isinstance(r, SendMessage)][-1]
    assert "Ğolib mavzu" in res_msg
    assert "AI Agent + Tool Calling" in res_msg
    assert "12 ovoz" in res_msg
    assert "60.0%" in res_msg
    assert check_new_uzbek_alphabet_issues(res_msg) == []

    # 6. Sunday digest owner notification also includes the Saturday poll winner summary
    before_dig = len(session.requests)
    ok_dig, _, _ = await scheduler.publish_weekly_digest(dry_run=False, use_ai=False)
    assert ok_dig is True
    owner_notifs = [
        r.text for r in session.requests[before_dig:]
        if isinstance(r, SendMessage) and str(r.chat_id) == str(settings.owner_id)
    ]
    assert owner_notifs and "60.0%" in owner_notifs[-1] and "AI Agent + Tool Calling" in owner_notifs[-1]

    # 7. Tie & empty-poll formatting checks
    tie_html = format_poll_results_html({
        "question": "Sinov savoli?",
        "total_voters": 10,
        "rows": [
            {"index": 0, "text": "A", "votes": 5, "percent": 50.0},
            {"index": 1, "text": "B", "votes": 5, "percent": 50.0},
        ],
        "winners": [
            {"index": 0, "text": "A", "votes": 5, "percent": 50.0},
            {"index": 1, "text": "B", "votes": 5, "percent": 50.0},
        ],
        "is_tie": True,
    })
    assert "Durang" in tie_html and "50.0%" in tie_html
    assert "topilmadi" in format_poll_results_html(None)
