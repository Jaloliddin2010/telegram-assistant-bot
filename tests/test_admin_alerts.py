"""Tests for AdminAlertManager (Gemini limits/timeouts, scheduler errors, digest source health, cooldown, redaction)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from assistant.alerts import (
    DEFAULT_ALERT_COOLDOWN_SECONDS,
    AdminAlertManager,
    classify_gemini_alert_type,
    sanitize_alert_text,
)
from assistant.gemini_client import GeminiLimitError, GeminiTimeout
from assistant.news_fetcher import DIGEST_CATEGORIES, CategoryFetchResult, WeeklyDigestReport
from assistant.scheduler import DailyChannelScheduler
from assistant.service import Outcome
from assistant.db import ContentQueueDB
from tests.conftest import Clock


def _make_report(ok_sources: int, total_sources: int = 18) -> WeeklyDigestReport:
    return WeeklyDigestReport(
        fetched_at=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
        days=7,
        categories=[
            CategoryFetchResult(category=cat, items=[], sources_checked=2, sources_ok=0)
            for cat in DIGEST_CATEGORIES
        ],
        total_sources=total_sources,
        ok_sources=ok_sources,
    )


def test_sanitize_alert_text_redacts_secrets_and_truncates():
    raw = (
        "Error calling https://api.example.com?key=secret_q_12345 with "
        "AIzaSyD1234567890abcdefghijklmnop and token 123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345 "
        "Bearer eyJhbGciOiJIUzI1NiJ9.payload and GEMINI_API_KEY=my_custom_key_999 "
        + ("x" * 300)
    )
    cleaned = sanitize_alert_text(raw, secrets=("my_custom_key_999",))
    assert "secret_q_12345" not in cleaned
    assert "AIzaSyD1234567890abcdefghijklmnop" not in cleaned
    assert "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9.payload" not in cleaned
    assert "my_custom_key_999" not in cleaned
    assert len(cleaned) <= 220


def test_classify_gemini_alert_type():
    assert classify_gemini_alert_type(GeminiLimitError("limit")) == "gemini_limit"
    assert classify_gemini_alert_type(GeminiTimeout("timeout")) == "gemini_timeout"
    assert classify_gemini_alert_type(TimeoutError("boom")) == "gemini_timeout"
    assert classify_gemini_alert_type(RuntimeError("HTTP 429 RESOURCE_EXHAUSTED")) == "gemini_limit"
    assert classify_gemini_alert_type(RuntimeError("request timed out")) == "gemini_timeout"
    assert classify_gemini_alert_type(RuntimeError("syntax error")) is None


@pytest.mark.asyncio
async def test_alert_manager_cooldown_per_type():
    clock = Clock(start=1000.0)
    bot = MagicMock()
    bot.send_message = AsyncMock()
    mgr = AdminAlertManager(owner_id=5405236345, cooldown_seconds=DEFAULT_ALERT_COOLDOWN_SECONDS, clock=clock)

    assert await mgr.send_alert(bot, "gemini_limit", "Limit tugadi", "429") is True
    assert bot.send_message.call_count == 1

    # Same alert type within 60 minutes -> suppressed
    clock.advance(3599.0)
    assert await mgr.send_alert(bot, "gemini_limit", "Limit tugadi", "429") is False
    assert bot.send_message.call_count == 1

    # Different alert type within 60 minutes -> allowed
    assert await mgr.send_alert(bot, "gemini_timeout", "Timeout", "60s") is True
    assert bot.send_message.call_count == 2

    # After 60 minutes -> same alert type allowed again
    clock.advance(2.0)
    assert await mgr.send_alert(bot, "gemini_limit", "Limit tugadi", "429") is True
    assert bot.send_message.call_count == 3


@pytest.mark.asyncio
async def test_dm_gemini_limit_and_timeout_trigger_redacted_alerts(make_harness):
    err_limit = GeminiLimitError("429 quota AIzaSyD1234567890abcdefghijklmnop")
    err_timeout = GeminiTimeout("request timed out after 60s")
    harness = make_harness(auto_send=False, responses=[err_limit, err_timeout])
    harness.set_connection("conn_1")

    outcome1 = await harness.feed_business_message("Salom", chat_id=101, message_id=1)
    assert outcome1 == Outcome.limited
    send_msgs = [r for r in harness.session.requests if r.__class__.__name__ == "SendMessage"]
    assert len(send_msgs) == 1
    assert send_msgs[0].chat_id == harness.owner_id
    assert "AIzaSyD1234567890abcdefghijklmnop" not in send_msgs[0].text
    assert "429" in send_msgs[0].text

    # Clear limit state and test timeout alert (independent type)
    harness.assistant.state.limit_until = 0.0
    outcome2 = await harness.feed_business_message("Salom2", chat_id=102, message_id=2)
    assert outcome2 == Outcome.error
    send_msgs = [r for r in harness.session.requests if r.__class__.__name__ == "SendMessage"]
    assert len(send_msgs) == 2
    assert "timeout" in send_msgs[1].text.lower()


@pytest.mark.asyncio
async def test_scheduler_error_and_digest_sources_low_alerts(tmp_path: Path):
    clock = Clock(start=5000.0)
    bot = MagicMock()
    bot.send_message = AsyncMock()
    db = ContentQueueDB(db_path=tmp_path / "alerts.db")
    alerts = AdminAlertManager(owner_id=5405236345, clock=clock)

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_channel_post = AsyncMock(side_effect=RuntimeError("HTTP 429 quota exceeded"))

    scheduler = DailyChannelScheduler(
        bot=bot,
        assistant=assistant,
        owner_id=5405236345,
        db=db,
        alerts=alerts,
    )

    # 1. Gemini 429 in scheduler generation sends alert and uses fallback cleanly
    _, source = await scheduler._generate_unified_post(
        topic="Test",
        fallback_raw="⚡️ <b>Test</b>\n\n🧠 💻 ⚙️ 📌\n\n```python\na=1\nb=2\nprint(a+b)\n```",
        use_ai=True,
    )
    assert source == "fallback"
    assert bot.send_message.call_count == 1
    assert "429" in bot.send_message.call_args.kwargs["text"]

    # 2. Scheduler guarded job error sends alert with redacted token
    async def boom() -> None:
        raise RuntimeError("boom token=123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345")

    await scheduler._run_guarded_job("daily_channel_post_2000", boom())
    assert bot.send_message.call_count == 2
    err_alert = bot.send_message.call_args.kwargs["text"]
    assert "daily_channel_post_2000" in err_alert
    assert "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345" not in err_alert

    # 3. Digest sources low: 9/18 (half) does NOT alert; 8/18 (> half failed) DOES alert
    bot.send_message.reset_mock()
    await scheduler.build_weekly_digest(use_ai=False, report=_make_report(9, 18))
    bot.send_message.assert_not_called()

    await scheduler.build_weekly_digest(use_ai=False, report=_make_report(8, 18), emit_alerts=False)
    bot.send_message.assert_not_called()

    await scheduler.build_weekly_digest(use_ai=False, report=_make_report(8, 18))
    assert bot.send_message.call_count == 1
    assert "10/18" in bot.send_message.call_args.kwargs["text"]

    # Cooldown suppresses repeated digest_sources_low within 60 minutes
    await scheduler.build_weekly_digest(use_ai=False, report=_make_report(2, 18))
    assert bot.send_message.call_count == 1
