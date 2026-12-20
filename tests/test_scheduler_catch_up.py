"""Tests for idempotent scheduler catch-up of missed 20:00 daily and 23:00 /special posts."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from assistant.db import ContentQueueDB
from assistant.scheduler import TZ_TASHKENT, DailyChannelScheduler


def _make_scheduler(tmp_path: Path, channel_id: str | None = "@Jumanazarov_Coder"):
    db = ContentQueueDB(tmp_path / "catchup.db")
    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 101
    bot.send_message = AsyncMock(return_value=sent_msg)

    assistant = MagicMock()
    assistant.channel_store.channel_id = channel_id
    # Return empty so scheduler cleanly uses curated valid fallback HTML
    assistant.generate_channel_post = AsyncMock(return_value="")
    assistant.generate_special_channel_post = AsyncMock(return_value="")

    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)
    return sched, db, bot


@pytest.mark.asyncio
async def test_catch_up_publishes_missed_daily_2000_today_and_blocks_duplicate(tmp_path: Path):
    sched, db, bot = _make_scheduler(tmp_path)
    # 2026-12-20 21:15 +05: today's 20:00 is overdue, today's 23:00 is not yet due
    now = datetime(2026, 12, 20, 21, 15, 0, tzinfo=TZ_TASHKENT)

    first = await sched.catch_up_missed_posts(now=now, use_ai=False)
    assert first["daily_published"] is True
    assert first["daily_target_date"] == "2026-12-20"
    assert first["special_published"] == []
    assert db.get_last_daily_post_date() == "2026-12-20"

    channel_calls = [
        c for c in bot.send_message.call_args_list if c.kwargs.get("chat_id") == "@Jumanazarov_Coder"
    ]
    assert len(channel_calls) == 1

    # Second run on the same day must be strictly idempotent (no duplicate post)
    second = await sched.catch_up_missed_posts(now=now, use_ai=False)
    assert second["daily_published"] is False
    assert second["special_published"] == []

    ok_dup, _, _ = await sched.publish_next(
        dry_run=False,
        use_ai=False,
        only_if_not_posted_today=True,
        target_date_str="2026-12-20",
    )
    assert ok_dup is False

    channel_calls_after = [
        c for c in bot.send_message.call_args_list if c.kwargs.get("chat_id") == "@Jumanazarov_Coder"
    ]
    assert len(channel_calls_after) == 1


@pytest.mark.asyncio
async def test_catch_up_publishes_missed_yesterday_daily_and_special_then_allows_today_2000(tmp_path: Path):
    sched, db, bot = _make_scheduler(tmp_path)

    # Simulate restart on 2026-12-19 at 10:30 +05 after missing both 2026-12-18 20:00 and 23:00
    morning = datetime(2026, 12, 19, 10, 30, 0, tzinfo=TZ_TASHKENT)
    res_morning = await sched.catch_up_missed_posts(now=morning, use_ai=False)

    assert res_morning["daily_published"] is True
    assert res_morning["daily_target_date"] == "2026-12-18"
    assert res_morning["special_published"] == ["2026-12-18"]
    assert db.get_last_daily_post_date() == "2026-12-18"

    sp_18 = db.get_special_post_by_date("2026-12-18")
    assert sp_18 is not None
    assert sp_18["status"] == "sent"
    assert sp_18["is_sent"] == 1

    # Restart again at 14:00 on 2026-12-19 -> nothing duplicated
    afternoon = datetime(2026, 12, 19, 14, 0, 0, tzinfo=TZ_TASHKENT)
    res_afternoon = await sched.catch_up_missed_posts(now=afternoon, use_ai=False)
    assert res_afternoon["daily_published"] is False
    assert res_afternoon["special_published"] == []

    # At 20:05 on 2026-12-19 -> today's 20:00 post IS allowed to publish
    evening = datetime(2026, 12, 19, 20, 5, 0, tzinfo=TZ_TASHKENT)
    res_evening = await sched.catch_up_missed_posts(now=evening, use_ai=False)
    assert res_evening["daily_published"] is True
    assert res_evening["daily_target_date"] == "2026-12-19"
    assert db.get_last_daily_post_date() == "2026-12-19"


@pytest.mark.asyncio
async def test_catch_up_respects_existing_published_at_without_meta_key(tmp_path: Path):
    sched, db, bot = _make_scheduler(tmp_path)

    # First deploy scenario: a post already has published_at today, but scheduler_meta is empty
    next_post = db.get_next_pending()
    assert next_post is not None
    import sqlite3
    with sqlite3.connect(str(db.db_path)) as conn:
        conn.execute(
            "UPDATE content_queue SET status = 'published', published_at = ? WHERE day_number = ?",
            ("2026-12-20 20:00:05", next_post["day_number"]),
        )
        conn.commit()

    assert db.get_meta("last_daily_post_date") is None
    assert db.has_daily_post_for_date("2026-12-20") is True

    res = await sched.catch_up_missed_posts(
        now=datetime(2026, 12, 20, 21, 0, 0, tzinfo=TZ_TASHKENT),
        use_ai=False,
    )
    assert res["daily_published"] is False
    assert bot.send_message.call_count == 0


@pytest.mark.asyncio
async def test_catch_up_publishes_missed_special_today_after_2300_and_blocks_duplicate(tmp_path: Path):
    sched, db, bot = _make_scheduler(tmp_path)
    # Mark daily post as already sent for 2026-12-20 so only special 23:00 is overdue
    db.set_meta("last_daily_post_date", "2026-12-20")

    before_23 = datetime(2026, 12, 20, 22, 55, 0, tzinfo=TZ_TASHKENT)
    res_before = await sched.catch_up_missed_posts(now=before_23, use_ai=False)
    assert res_before["special_published"] == []

    after_23 = datetime(2026, 12, 20, 23, 10, 0, tzinfo=TZ_TASHKENT)
    res_after = await sched.catch_up_missed_posts(now=after_23, use_ai=False)
    assert res_after["special_published"] == ["2026-12-20"]

    sp_20 = db.get_special_post_by_date("2026-12-20")
    assert sp_20 is not None
    assert sp_20["status"] == "sent"
    assert sp_20["is_sent"] == 1

    # Duplicate check after restart
    res_repeat = await sched.catch_up_missed_posts(now=after_23, use_ai=False)
    assert res_repeat["special_published"] == []


@pytest.mark.asyncio
async def test_catch_up_handles_missing_channel_without_crashing(tmp_path: Path):
    sched, db, bot = _make_scheduler(tmp_path, channel_id=None)
    # Mark special post skipped so only daily is checked with missing channel
    import sqlite3
    with sqlite3.connect(str(db.db_path)) as conn:
        conn.execute("UPDATE scheduled_special_posts SET status = 'skipped'")
        conn.commit()

    res = await sched.catch_up_missed_posts(
        now=datetime(2026, 12, 20, 21, 0, 0, tzinfo=TZ_TASHKENT),
        use_ai=False,
    )
    assert res["daily_published"] is False
    assert res["special_published"] == []
    assert bot.send_message.call_count == 0
