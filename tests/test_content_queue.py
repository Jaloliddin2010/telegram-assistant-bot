"""Tests for ContentQueueDB, HTML validator, and DailyChannelScheduler."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from assistant.db import ContentQueueDB, PLAN_TOPICS_30_DAYS
from assistant.html_formatter import (
    balance_html_tags,
    ensure_channel_footer,
    sanitize_markdown_to_html,
    validate_and_format_html,
)
from assistant.scheduler import DailyChannelScheduler


def test_html_formatter_markdown_conversion():
    raw = "**Bold text** and *italic text* and `inline code` and:\n> Blockquote text"
    converted = sanitize_markdown_to_html(raw)
    assert "<b>Bold text</b>" in converted
    assert "<i>italic text</i>" in converted
    assert "<code>inline code</code>" in converted
    assert "<blockquote>Blockquote text</blockquote>" in converted
    assert "**" not in converted


def test_html_formatter_tag_balancing():
    unbalanced = "<b>Bold text without close tag"
    balanced = balance_html_tags(unbalanced)
    assert balanced == "<b>Bold text without close tag</b>"


def test_html_formatter_footer():
    body = "Test content here."
    with_footer = ensure_channel_footer(body)
    assert "@ltzz_999" in with_footer
    assert "https://github.com/jumanazarov-coder" in with_footer


def test_html_formatter_validate_full():
    sample = (
        "**AI Engineer haqida**\n\n"
        "Man sinab ko'rganimda `LLM` ajoyib ishladi.\n\n"
        "Savollaringiz bormi? Izohlarda yozing 👇\n\n"
        "#ai_engineering #python"
    )
    is_valid, final_html, issues = validate_and_format_html(sample)
    assert is_valid is True
    assert "<b>AI Engineer haqida</b>" in final_html
    assert "<code>LLM</code>" in final_html
    assert "@ltzz_999" in final_html
    assert "**" not in final_html


def test_content_queue_db_lifecycle(tmp_path: Path):
    db_file = tmp_path / "test_queue.db"
    db = ContentQueueDB(db_path=db_file)

    # 1. Check all 30 days are seeded
    all_posts = db.get_all()
    assert len(all_posts) == 30
    assert len(PLAN_TOPICS_30_DAYS) == 30

    # 2. First pending should be day 1
    p1 = db.get_next_pending()
    assert p1 is not None
    assert p1["day_number"] == 1
    assert p1["status"] == "pending"

    # 3. Mark day 1 published -> next pending should be day 2
    db.mark_published(1)
    p2 = db.get_next_pending()
    assert p2 is not None
    assert p2["day_number"] == 2

    # 4. Mark day 2 failed -> get_by_day checks
    db.mark_failed(2, "Connection timed out")
    failed_post = db.get_by_day(2)
    assert failed_post is not None
    assert failed_post["status"] == "failed"
    assert "Connection timed out" in failed_post["error_message"]

    # 5. Reset queue restores all 30 days to pending
    db.reset_queue()
    reset_p1 = db.get_next_pending()
    assert reset_p1 is not None
    assert reset_p1["day_number"] == 1
    assert reset_p1["status"] == "pending"
    for post in db.get_all():
        assert post["status"] == "pending"


@pytest.mark.asyncio
async def test_scheduler_dry_run(tmp_path: Path):
    db_file = tmp_path / "sched_test.db"
    db = ContentQueueDB(db_path=db_file)

    bot = MagicMock()
    bot.send_message = AsyncMock()

    assistant = MagicMock()
    assistant.channel_store.channel_id = "-1002343989996"

    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)

    # Dry run should succeed and not send message to Telegram
    success, msg, data = await scheduler.publish_next(dry_run=True)
    assert success is True
    assert "[DRY-RUN]" in msg
    assert data is not None
    assert data["day_number"] == 1
    bot.send_message.assert_not_called()

    # Next pending should still be day 1 after dry-run
    p1 = db.get_next_pending()
    assert p1["day_number"] == 1


@pytest.mark.asyncio
async def test_scheduler_publish_next_success(tmp_path: Path):
    db_file = tmp_path / "sched_test2.db"
    db = ContentQueueDB(db_path=db_file)

    bot = MagicMock()
    bot.send_message = AsyncMock()

    assistant = MagicMock()
    assistant.channel_store.channel_id = "-1002343989996"

    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)

    success, msg, post = await scheduler.publish_next(dry_run=False)
    assert success is True
    assert bot.send_message.call_count >= 1

    # Check that link preview was disabled
    call_kwargs = bot.send_message.call_args_list[0].kwargs
    assert call_kwargs["chat_id"] == "-1002343989996"
    assert call_kwargs["parse_mode"] == "HTML"
    assert call_kwargs["link_preview_options"].is_disabled is True

    # Check DB was updated to published
    updated = db.get_by_day(1)
    assert updated["status"] == "published"
    assert updated["published_at"] is not None
