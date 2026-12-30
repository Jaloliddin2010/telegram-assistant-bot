from __future__ import annotations

import asyncio
import gc
from pathlib import Path

import pytest
from aiogram.methods import GetBusinessConnection, SendMessage

from assistant.gemini_client import (
    GeminiAuthError,
    GeminiError,
    GeminiLimitError,
    GeminiTimeout,
)
from assistant.prompts import SKIP_TOKEN
from assistant.service import Outcome


@pytest.mark.asyncio
async def test_preview_mode_does_not_send_and_appends_file(make_harness):
    harness = make_harness(auto_send=False, responses=["Salom, yaxshimisiz!"])
    harness.set_connection("conn_1")

    outcome = await harness.feed_business_message(
        "Salom",
        connection_id="conn_1",
        chat_id=1001,
        message_id=1,
    )
    assert outcome == Outcome.previewed

    # Telegram SendMessage should NOT have been called
    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 0

    # Preview sink was called
    assert len(harness.previews) == 1
    assert harness.previews[0].reply == "Salom, yaxshimisiz!"

    # Written to previews.jsonl
    previews_file = harness.data_dir / "previews.jsonl"
    assert previews_file.exists()
    assert "Salom, yaxshimisiz!" in previews_file.read_text(encoding="utf-8")

    # Unsent reply must NOT be in history
    history = harness.assistant.history.get("conn_1:1001")
    assert len(history) == 1
    assert history[0]["role"] == "other"


@pytest.mark.asyncio
async def test_connection_lookup_and_cache(make_harness):
    harness = make_harness(auto_send=False)
    # Set connection in session so lookup succeeds
    harness.set_connection("conn_lookup")

    outcome = await harness.feed_business_message(
        "Hi",
        connection_id="conn_lookup",
        chat_id=1002,
        message_id=1,
    )
    assert outcome == Outcome.previewed

    # Exactly one GetBusinessConnection request
    lookups = [r for r in harness.session.requests if isinstance(r, GetBusinessConnection)]
    assert len(lookups) == 1

    # Second message on same connection should use cache (no new GetBusinessConnection)
    await harness.feed_business_message(
        "Hi again",
        connection_id="conn_lookup",
        chat_id=1002,
        message_id=2,
    )
    lookups2 = [r for r in harness.session.requests if isinstance(r, GetBusinessConnection)]
    assert len(lookups2) == 1


@pytest.mark.asyncio
async def test_foreign_and_disabled_connection(make_harness):
    harness = make_harness()
    # Foreign connection (different owner ID)
    harness.set_connection("conn_foreign", user_id=99999999)
    outcome = await harness.feed_business_message(
        "Hey",
        connection_id="conn_foreign",
        chat_id=1003,
        message_id=1,
    )
    assert outcome == Outcome.foreign_connection
    assert len(harness.generator.calls) == 0

    # Disabled connection
    harness.set_connection("conn_disabled", is_enabled=False)
    outcome2 = await harness.feed_business_message(
        "Hey",
        connection_id="conn_disabled",
        chat_id=1004,
        message_id=2,
    )
    assert outcome2 == Outcome.connection_disabled
    assert len(harness.generator.calls) == 0


@pytest.mark.asyncio
async def test_owner_message_and_takeover(make_harness):
    harness = make_harness(overrides={"owner_takeover_minutes": 10})
    harness.set_connection("conn_1")

    # Owner sends message in chat 2001
    outcome = await harness.feed_business_message(
        "O'zim javob berdim",
        from_id=harness.owner_id,
        chat_id=2001,
        message_id=1,
    )
    assert outcome == Outcome.owner_message
    assert len(harness.generator.calls) == 0

    # Immediately after, friend writes in chat 2001 -> owner_active (suppressed)
    outcome2 = await harness.feed_business_message(
        "Rahmat",
        from_id=55555,
        chat_id=2001,
        message_id=2,
    )
    assert outcome2 == Outcome.owner_active
    assert len(harness.generator.calls) == 0

    # Advance clock beyond takeover window (10 minutes = 600s)
    harness.clock.advance(601)

    # Friend writes again -> now bot replies
    outcome3 = await harness.feed_business_message(
        "Yana savolim bor",
        from_id=55555,
        chat_id=2001,
        message_id=3,
    )
    assert outcome3 == Outcome.previewed
    assert len(harness.generator.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "wait_before", "wait_after", "expected_text"),
    [
        ({"owner_takeover_minutes": 15.0, "owner_takeover_seconds": 10.0}, 9.5, 0.6, "10 soniya"),
        ({"owner_takeover_minutes": 0.167, "owner_takeover_seconds": None}, 9.5, 0.6, "10.02 soniya"),
    ],
)
async def test_owner_takeover_10_second_cooldown(
    make_harness,
    overrides,
    wait_before,
    wait_after,
    expected_text,
):
    harness = make_harness(overrides=overrides)
    harness.set_connection("conn_1")

    assert expected_text in harness.assistant.start_text()

    outcome_owner = await harness.feed_business_message(
        "O'zim yozdim",
        from_id=harness.owner_id,
        chat_id=2010,
        message_id=1,
    )
    assert outcome_owner == Outcome.owner_message

    harness.clock.advance(wait_before)
    outcome_during = await harness.feed_business_message(
        "Hali 10 soniya bo'lmadi",
        from_id=55555,
        chat_id=2010,
        message_id=2,
    )
    assert outcome_during == Outcome.owner_active
    assert len(harness.generator.calls) == 0

    harness.clock.advance(wait_after)
    outcome_after = await harness.feed_business_message(
        "10 soniya o'tdi",
        from_id=55555,
        chat_id=2010,
        message_id=3,
    )
    assert outcome_after == Outcome.previewed
    assert len(harness.generator.calls) == 1


@pytest.mark.asyncio
async def test_single_message_replies_automatically_after_1s_debounce(make_harness):
    harness = make_harness(auto_send=True, responses=["Salom! Qanday yordam beray?"])
    harness.set_connection("conn_1")
    assert harness.settings.debounce_seconds == 1.0

    # Handler must return promptly while the tracked background timer runs
    outcome_initial = await harness.feed_business_message(
        "Salom",
        from_id=55555,
        chat_id=2019,
        message_id=1,
        wait_for_debounce=False,
    )
    assert outcome_initial == Outcome.debounced
    assert len(harness.assistant._background_tasks) == 1

    # Force GC to verify strong task references prevent premature collection
    gc.collect()
    assert len(harness.assistant._background_tasks) == 1
    assert len(harness.generator.calls) == 0

    # Without any second message, the bot replies automatically after 1.0s
    await asyncio.sleep(1.3)

    assert len(harness.assistant._background_tasks) == 0
    assert len(harness.generator.calls) == 1
    assert harness.assistant.outcomes[-1] == Outcome.sent
    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 1
    assert send_calls[0].chat_id == 2019
    assert send_calls[0].text == "Salom! Qanday yordam beray?"


@pytest.mark.asyncio
async def test_dm_debounce_groups_rapid_messages_with_1s_default(make_harness):
    harness = make_harness()
    harness.set_connection("conn_1")
    assert harness.settings.debounce_seconds == 1.0

    # Replace sleep with a controllable hook to confirm timer cancellation and exact 1.0s delay
    recorded_delays: list[float] = []
    first_entered = asyncio.Event()
    release_second = asyncio.Event()

    async def fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)
        if not first_entered.is_set():
            first_entered.set()
            await asyncio.Event().wait()  # wait until cancelled by message 2
        else:
            await release_second.wait()

    harness.assistant._sleep = fake_sleep

    # Message 1 starts background timer task 1
    outcome1 = await harness.feed_business_message(
        "Salom",
        from_id=55555,
        chat_id=2020,
        message_id=1,
        wait_for_debounce=False,
    )
    assert outcome1 == Outcome.debounced
    await first_entered.wait()
    task1 = harness.assistant._debounce_tasks["conn_1:2020"]

    # Message 2 cancels timer task 1 and starts fresh 1.0s timer task 2
    outcome2 = await harness.feed_business_message(
        "Narxi qancha?",
        from_id=55555,
        chat_id=2020,
        message_id=2,
        wait_for_debounce=False,
    )
    assert outcome2 == Outcome.debounced
    task2 = harness.assistant._debounce_tasks["conn_1:2020"]
    assert task2 is not task1

    await asyncio.sleep(0)
    assert task1.cancelled() is True
    assert len(harness.generator.calls) == 0

    release_second.set()
    await harness.assistant.await_pending_debounces()

    assert recorded_delays == [1.0, 1.0]
    assert harness.assistant.outcomes[-1] == Outcome.previewed
    assert len(harness.generator.calls) == 1
    assert "Salom" in harness.generator.calls[0]["user"]
    assert "Narxi qancha?" in harness.generator.calls[0]["user"]


@pytest.mark.asyncio
async def test_dm_debounce_cancelled_when_owner_replies_during_wait(make_harness):
    harness = make_harness(overrides={"debounce_seconds": 1.0, "owner_takeover_seconds": 10.0})
    harness.set_connection("conn_1")

    entered = asyncio.Event()

    async def fake_sleep(delay: float) -> None:
        entered.set()
        await asyncio.Event().wait()

    harness.assistant._sleep = fake_sleep

    outcome1 = await harness.feed_business_message(
        "Javob kutyapman",
        from_id=55555,
        chat_id=2021,
        message_id=1,
        wait_for_debounce=False,
    )
    assert outcome1 == Outcome.debounced
    await entered.wait()
    task1 = harness.assistant._debounce_tasks["conn_1:2021"]

    # Owner replies during the 1.0s debounce window -> timer cancelled immediately
    outcome_owner = await harness.feed_business_message(
        "O'zim javob berdim",
        from_id=harness.owner_id,
        chat_id=2021,
        message_id=2,
        wait_for_debounce=False,
    )
    assert outcome_owner == Outcome.owner_message
    await harness.assistant.await_pending_debounces()

    assert task1.cancelled() is True
    assert len(harness.generator.calls) == 0
    assert len(harness.assistant._background_tasks) == 0


@pytest.mark.asyncio
async def test_single_short_dm_replies_and_logs_errors_clearly(make_harness, caplog):
    import logging
    from unittest.mock import AsyncMock
    from assistant.gemini_client import classify_failure

    caplog.set_level(logging.INFO)
    harness = make_harness(
        auto_send=True,
        responses=[
            "Va alaykum assalom! Qanday yordam kerak? 😊",
            GeminiError("404 NOT_FOUND model missing"),
            "Albatta, yozavering!",
        ],
    )
    conn = harness.set_connection("conn_short_1")
    await harness.feed_connection_update(conn)
    assert "conn_short_1" in harness.assistant.connections

    # 1. Single short DM ("salom") with DEBOUNCE_SECONDS=1.0 replies automatically without waiting for 2nd message
    outcome1 = await harness.feed_business_message(
        "salom",
        from_id=6101,
        chat_id=6101,
        message_id=1,
        connection_id="conn_short_1",
        wait_for_debounce=True,
    )
    assert outcome1 == Outcome.sent
    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage) and r.chat_id == 6101]
    assert len(send_calls) == 1
    assert send_calls[0].business_connection_id == "conn_short_1"
    assert "Sent DM reply" in caplog.text

    # 2. Gemini returning None must NOT be silently swallowed as skipped
    orig_generate = harness.generator.generate
    harness.generator.generate = AsyncMock(return_value=None)
    try:
        outcome2 = await harness.feed_business_message(
            "narxi qancha?",
            from_id=6102,
            chat_id=6102,
            message_id=2,
            connection_id="conn_short_1",
            wait_for_debounce=True,
        )
    finally:
        harness.generator.generate = orig_generate
    assert outcome2 == Outcome.error
    assert "None/empty reply" in caplog.text

    # 3. 404 model error is explicitly classified and logged
    err_404 = classify_failure("models/bad-model is not found", status=404)
    assert "404" in err_404.message and "GEMINI_MODEL" in err_404.message

    outcome3 = await harness.feed_business_message(
        "bot kerak",
        from_id=6103,
        chat_id=6103,
        message_id=3,
        connection_id="conn_short_1",
        wait_for_debounce=True,
    )
    assert outcome3 == Outcome.error
    assert "404 NOT_FOUND" in caplog.text

    # 4. Expired owner takeover entry is cleaned up and never blocks a single DM
    harness.assistant.takeovers[6104] = harness.clock() - 5.0
    outcome4 = await harness.feed_business_message(
        "salom, savolim bor",
        from_id=6104,
        chat_id=6104,
        message_id=4,
        connection_id="conn_short_1",
        wait_for_debounce=True,
    )
    assert outcome4 == Outcome.sent
    assert 6104 not in harness.assistant.takeovers


@pytest.mark.asyncio
async def test_dm_standard_uzbek_latin_strips_turkish_letters(make_harness):
    from assistant.service import to_standard_uzbek_latin

    # Turkish diacritics converted to standard Uzbek Latin; URLs/handles/commands/Cyrillic preserved
    raw = (
        "Yaxşımısız, çiroyli ğoya öylab ülgürdingiz! "
        "Köring: https://example.com/ş_path @shohruh_dev /show_status"
    )
    cleaned = to_standard_uzbek_latin(raw)
    for bad in ("ş", "ç", "ğ", "ö", "ü", "ı", "Ş", "Ç", "Ğ", "Ö", "Ü", "İ"):
        assert bad not in cleaned.replace("https://example.com/ş_path", "")
    assert "Yaxshimisiz, chiroyli g'oya o'ylab ulgurdingiz!" in cleaned
    assert "https://example.com/ş_path" in cleaned
    assert "@shohruh_dev" in cleaned
    assert "/show_status" in cleaned
    assert to_standard_uzbek_latin("Здравствуйте! Как дела?") == "Здравствуйте! Как дела?"

    # End-to-end DM reply strips Turkish letters before sending
    harness = make_harness(
        auto_send=True,
        responses=["Hozir tekşirib, çiroyli ğoya öylab javob beraman!"],
        overrides={"debounce_seconds": 0.0},
    )
    harness.set_connection("conn_std")
    outcome = await harness.feed_business_message(
        "salom",
        from_id=6201,
        chat_id=6201,
        message_id=1,
        connection_id="conn_std",
    )
    assert outcome == Outcome.sent
    sent = next(r for r in harness.session.requests if isinstance(r, SendMessage) and r.chat_id == 6201)
    assert sent.text == "Hozir tekshirib, chiroyli g'oya o'ylab javob beraman!"


@pytest.mark.asyncio
async def test_ignored_bot_messages(make_harness):
    harness = make_harness()
    harness.set_connection("conn_1")

    # is_bot = True
    outcome = await harness.feed_business_message(
        "I am a bot",
        from_id=777,
        is_bot=True,
        chat_id=3001,
        message_id=1,
    )
    assert outcome == Outcome.ignored_bot

    # via_business_bot = True
    outcome2 = await harness.feed_business_message(
        "Via business bot",
        via_business_bot=True,
        chat_id=3001,
        message_id=2,
    )
    assert outcome2 == Outcome.ignored_bot
    assert len(harness.generator.calls) == 0


@pytest.mark.asyncio
async def test_deduplication_and_restart_persistence(make_harness):
    harness = make_harness()
    harness.set_connection("conn_1")

    outcome1 = await harness.feed_business_message("Test", chat_id=4001, message_id=100)
    assert outcome1 == Outcome.previewed

    # Duplicate message with same id
    outcome2 = await harness.feed_business_message("Test", chat_id=4001, message_id=100)
    assert outcome2 == Outcome.duplicate

    # Simulate restart
    harness.restart()
    outcome3 = await harness.feed_business_message("Test", chat_id=4001, message_id=100)
    assert outcome3 == Outcome.duplicate


@pytest.mark.asyncio
async def test_service_message_and_media_description(make_harness):
    harness = make_harness()
    harness.set_connection("conn_1")

    # Service message with no text/media
    outcome = await harness.feed_business_message(
        "",
        chat_id=5001,
        message_id=1,
        extra_fields={"text": None},
    )
    assert outcome == Outcome.unsupported

    # Sticker
    sticker_payload = {"sticker": {"file_id": "stk1", "file_unique_id": "u1", "type": "regular", "width": 512, "height": 512, "is_animated": False, "is_video": False, "emoji": "👍"}}
    outcome2 = await harness.feed_business_message(
        "",
        chat_id=5001,
        message_id=2,
        extra_fields={"text": None, **sticker_payload},
    )
    assert outcome2 == Outcome.previewed
    history = harness.assistant.history.get("conn_1:5001")
    assert "[sticker] 👍" in history[-1]["text"]


@pytest.mark.asyncio
async def test_history_isolated_per_connection_and_chat(make_harness):
    harness = make_harness()
    harness.set_connection("conn_A")
    harness.set_connection("conn_B")

    await harness.feed_business_message("Hello from chat 1", connection_id="conn_A", chat_id=6001, message_id=1)
    await harness.feed_business_message("Hello from chat 2", connection_id="conn_A", chat_id=6002, message_id=2)
    await harness.feed_business_message("Hello from conn B", connection_id="conn_B", chat_id=6001, message_id=3)

    hist_a1 = harness.assistant.history.get("conn_A:6001")
    hist_a2 = harness.assistant.history.get("conn_A:6002")
    hist_b1 = harness.assistant.history.get("conn_B:6001")

    assert len(hist_a1) == 1 and "chat 1" in hist_a1[0]["text"]
    assert len(hist_a2) == 1 and "chat 2" in hist_a2[0]["text"]
    assert len(hist_b1) == 1 and "conn B" in hist_b1[0]["text"]


@pytest.mark.asyncio
async def test_skip_token(make_harness):
    harness = make_harness(responses=[SKIP_TOKEN])
    harness.set_connection("conn_1")

    outcome = await harness.feed_business_message("Ok", chat_id=7001, message_id=1)
    assert outcome == Outcome.skipped
    assert len(harness.previews) == 0


@pytest.mark.asyncio
async def test_auto_send_flow_and_chunking(make_harness):
    long_reply = "A" * 4500  # Longer than 4000 characters
    harness = make_harness(auto_send=True, responses=[long_reply])
    harness.set_connection("conn_1")

    outcome = await harness.feed_business_message("Savol", chat_id=8001, message_id=1)
    assert outcome == Outcome.sent

    # Verify SendMessage calls: split into 2 chunks (4000 and 500)
    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 2
    assert len(send_calls[0].text) == 4000
    assert len(send_calls[1].text) == 500
    assert send_calls[0].business_connection_id == "conn_1"

    # Successfully sent reply added to history
    history = harness.assistant.history.get("conn_1:8001")
    assert len(history) == 2
    assert history[1]["role"] == "owner"


@pytest.mark.asyncio
async def test_auto_send_permission_denied(make_harness):
    harness = make_harness(auto_send=True)
    # Connection has can_reply=False
    harness.set_connection("conn_no_rights", can_reply=False)

    outcome = await harness.feed_business_message("Hey", connection_id="conn_no_rights", chat_id=9001, message_id=1)
    assert outcome == Outcome.permission_denied

    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 0


@pytest.mark.asyncio
async def test_auto_send_owner_typed_during_generation(make_harness):
    harness = make_harness(auto_send=True, overrides={"owner_takeover_minutes": 10})
    harness.set_connection("conn_1")

    # Set hook on generator to simulate owner typing before generation completes
    async def _owner_types():
        harness.assistant.takeovers[9002] = harness.clock() + 600

    harness.generator.hook = _owner_types

    outcome = await harness.feed_business_message("Savol", chat_id=9002, message_id=1)
    assert outcome == Outcome.owner_active

    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 0


@pytest.mark.asyncio
async def test_owner_commands_and_stranger_start(make_harness):
    harness = make_harness()

    # Owner /pause
    await harness.feed_direct_message("/pause", from_id=harness.owner_id, is_command=True)
    assert harness.assistant.state.paused is True

    # Pause persists across restart
    harness.restart()
    assert harness.assistant.state.paused is True

    # Owner /resume
    await harness.feed_direct_message("/resume", from_id=harness.owner_id, is_command=True)
    assert harness.assistant.state.paused is False

    # Owner /status
    await harness.feed_direct_message("/status", from_id=harness.owner_id, is_command=True)
    last_msg = harness.session.requests[-1]
    assert isinstance(last_msg, SendMessage)
    assert "Assistant Status" in last_msg.text

    # Stranger /start
    stranger_id = 999999
    await harness.feed_direct_message("/start", from_id=stranger_id, is_command=True)
    last_msg2 = harness.session.requests[-1]
    assert isinstance(last_msg2, SendMessage)
    assert "shaxsiy yordamchi bot" in last_msg2.text
    # Profile facts not leaked
    assert "Alisher" not in last_msg2.text

    # Stranger random message: ignored (no SendMessage added)
    req_count = len(harness.session.requests)
    await harness.feed_direct_message("Salom bot", from_id=stranger_id)
    assert len(harness.session.requests) == req_count


@pytest.mark.asyncio
async def test_rate_limit_and_resume(make_harness):
    limit_err = GeminiLimitError("Rate limit hit", resets_at=1700001000.0)
    harness = make_harness(responses=[limit_err])
    harness.set_connection("conn_1")

    outcome = await harness.feed_business_message("Test", chat_id=9003, message_id=1)
    assert outcome == Outcome.limited
    assert harness.assistant.state.limit_until == 1700001000.0

    # While limited, another message also gets Outcome.limited without calling Gemini
    outcome2 = await harness.feed_business_message("Test2", chat_id=9003, message_id=2)
    assert outcome2 == Outcome.limited
    assert len(harness.generator.calls) == 1

    # /resume clears limit
    harness.assistant.resume()
    assert harness.assistant.state.limit_until == 0.0
