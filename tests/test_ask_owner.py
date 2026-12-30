"""Tests for [[ASK_OWNER]] escalation and OWNER_ID reply forwarding."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, Update, User

from assistant.prompts import ASK_OWNER_TOKEN, build_system_prompt
from assistant.service import Outcome


def test_prompt_forbids_dodging_and_requires_ask_owner_marker():
    assert ASK_OWNER_TOKEN == "[[ASK_OWNER]]"
    prompt = build_system_prompt("Ism: Jaloliddin", "2026-12-19 22:45:00")
    assert ASK_OWNER_TOKEN in prompt
    assert "Jaloliddinning o'zi bilan aniqlashtirasiz" in prompt
    assert "o'ziga yozing" in prompt
    assert "men aniq javob bera olmayman" in prompt
    assert "STRICTLY FORBIDDEN" in prompt

    profile_text = Path("profile.md").read_text(encoding="utf-8")
    assert ASK_OWNER_TOKEN in profile_text
    assert "Jaloliddin Jumanazarov" in profile_text
    assert "JUMANAZAROV" in profile_text
    assert "06:00 – 23:00" in profile_text
    assert "$150 – $2000" in profile_text
    assert "@jumanazarov.coder" in profile_text
    assert "efootball kir" in profile_text
    assert "aloo ef gr" in profile_text
    assert "Jaloliddinning o'zi bilan kelishib olishingiz kerak" not in profile_text
    assert "Jaloliddinning o'zi bilan bog'lanib ko'ring" not in profile_text

    loaded_prompt = build_system_prompt(profile_text, "2026-12-19 23:08:00")
    assert loaded_prompt.count(ASK_OWNER_TOKEN) >= 3
    assert "NEVER return [[ASK_OWNER]]" in loaded_prompt
    assert "06:00 – 23:00" in loaded_prompt
    assert "Return [[ASK_OWNER]] ONLY" in loaded_prompt
    assert "sayt qancha turadi" in loaded_prompt
    assert "bot narxi qancha" in loaded_prompt
    assert "$150 – $2000" in loaded_prompt
    assert "50% oldindan" in loaded_prompt


@pytest.mark.asyncio
async def test_ask_owner_escalation_and_owner_reply_forwarding_auto_send(make_harness):
    harness = make_harness(
        auto_send=True,
        responses=[ASK_OWNER_TOKEN],
        overrides={"debounce_seconds": 0.0},
    )
    harness.set_connection("conn_1")

    # 1. Client asks a question Gemini cannot answer from profile.md
    outcome = await harness.feed_business_message(
        "Aniq narxi necha pul?",
        from_id=7701,
        from_name="Ali",
        chat_id=7701,
        message_id=11,
        extra_fields={
            "from": {"id": 7701, "is_bot": False, "first_name": "Ali", "username": "ali_dev"}
        },
    )
    assert outcome == Outcome.asked_owner

    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 2

    owner_req = next(r for r in send_calls if r.chat_id == harness.owner_id)
    client_holding = next(r for r in send_calls if r.chat_id == 7701)

    assert "❓ Mijoz savoli (#1, @ali_dev): Aniq narxi necha pul?" in owner_req.text
    assert "reply qilib javob yozing" in owner_req.text
    assert client_holding.business_connection_id == "conn_1"
    assert "Hozir aniq javobini tekşirib, sizga yozaman." == client_holding.text

    # DB stores pending question with owner_message_id
    row = harness.assistant._get_db().get_owner_question_by_reply(request_id=1)
    assert row is not None
    assert row["status"] == "pending"
    owner_msg_id = row["owner_message_id"]
    assert isinstance(owner_msg_id, int)

    # 2. OWNER_ID replies to the bot's escalation message
    owner_reply_update = Update(
        update_id=501,
        message=Message(
            message_id=501,
            date=datetime.now(),
            chat=Chat(id=harness.owner_id, type="private"),
            from_user=User(id=harness.owner_id, is_bot=False, first_name="Owner"),
            text="1 200 000 so'm, 5 kunda tayyor bo'ladi.",
            reply_to_message=Message(
                message_id=owner_msg_id,
                date=datetime.now(),
                chat=Chat(id=harness.owner_id, type="private"),
                text=owner_req.text,
            ),
        ),
    )
    await harness.dp.feed_update(harness.bot, owner_reply_update)

    send_calls_after = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls_after) == 4

    forwarded = send_calls_after[2]
    confirmation = send_calls_after[3]
    assert forwarded.chat_id == 7701
    assert forwarded.business_connection_id == "conn_1"
    assert forwarded.text == "1 200 000 so'm, 5 kunda tayyor bo'ladi."
    assert confirmation.chat_id == harness.owner_id
    assert confirmation.text == "✅ Javob mijozga yuborildi."

    # History contains the owner's forwarded reply for future context
    hist = harness.assistant.history.get("conn_1:7701")
    assert any(item["role"] == "owner" and "1 200 000 so'm" in item["text"] for item in hist)

    row_after = harness.assistant._get_db().get_owner_question_by_reply(request_id=1)
    assert row_after is not None
    assert row_after["status"] == "answered"
    assert row_after["answer"] == "1 200 000 so'm, 5 kunda tayyor bo'ladi."

    # 3. Duplicate reply to the same question does not double-send to client
    dup_reply = Update(
        update_id=502,
        message=Message(
            message_id=502,
            date=datetime.now(),
            chat=Chat(id=harness.owner_id, type="private"),
            from_user=User(id=harness.owner_id, is_bot=False, first_name="Owner"),
            text="Qo'shimcha javob",
            reply_to_message=Message(
                message_id=owner_msg_id,
                date=datetime.now(),
                chat=Chat(id=harness.owner_id, type="private"),
                text=owner_req.text,
            ),
        ),
    )
    await harness.dp.feed_update(harness.bot, dup_reply)
    send_calls_dup = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls_dup) == 5
    assert send_calls_dup[-1].chat_id == harness.owner_id
    assert "avval javob yuborilgan" in send_calls_dup[-1].text


@pytest.mark.asyncio
async def test_ask_owner_preview_mode_and_request_id_fallback(make_harness):
    harness = make_harness(
        auto_send=False,
        responses=[f"  {ASK_OWNER_TOKEN}  "],
        overrides={"debounce_seconds": 0.0},
    )
    harness.set_connection("conn_1")

    outcome = await harness.feed_business_message(
        "Ertaga uchrashamizmi?",
        from_id=8802,
        from_name="Sardor",
        chat_id=8802,
        message_id=22,
    )
    assert outcome == Outcome.asked_owner

    # Preview mode: OWNER_ID gets the question, client is NOT messaged automatically
    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls) == 1
    assert send_calls[0].chat_id == harness.owner_id
    assert "#1, Sardor" in send_calls[0].text
    assert len(harness.previews) == 1
    assert "Escalated to owner (#1)" in harness.previews[0].note

    # Owner reply matches via fallback #1 even if message_id differs
    fallback_reply = Update(
        update_id=601,
        message=Message(
            message_id=601,
            date=datetime.now(),
            chat=Chat(id=harness.owner_id, type="private"),
            from_user=User(id=harness.owner_id, is_bot=False, first_name="Owner"),
            text="Ha, soat 18:00 da ko'rishamiz.",
            reply_to_message=Message(
                message_id=999999,
                date=datetime.now(),
                chat=Chat(id=harness.owner_id, type="private"),
                text=send_calls[0].text,
            ),
        ),
    )
    await harness.dp.feed_update(harness.bot, fallback_reply)

    send_calls_after = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    assert len(send_calls_after) == 3
    assert send_calls_after[1].chat_id == 8802
    assert send_calls_after[1].business_connection_id == "conn_1"
    assert send_calls_after[2].chat_id == harness.owner_id
    assert send_calls_after[2].text == "✅ Javob mijozga yuborildi."


@pytest.mark.asyncio
async def test_ask_owner_ignores_stranger_and_unrelated_owner_reply(make_harness):
    harness = make_harness(
        auto_send=True,
        responses=[ASK_OWNER_TOKEN],
        overrides={"debounce_seconds": 0.0},
    )
    harness.set_connection("conn_1")
    await harness.feed_business_message("Maxsus shart?", from_id=9901, chat_id=9901, message_id=1)

    baseline_count = len([r for r in harness.session.requests if isinstance(r, SendMessage)])

    # Stranger replying with #1 must be silently ignored
    stranger_update = Update(
        update_id=701,
        message=Message(
            message_id=701,
            date=datetime.now(),
            chat=Chat(id=123123, type="private"),
            from_user=User(id=123123, is_bot=False, first_name="Stranger"),
            text="Fake answer",
            reply_to_message=Message(
                message_id=1001,
                date=datetime.now(),
                chat=Chat(id=123123, type="private"),
                text="❓ Mijoz savoli (#1, User): Maxsus shart?",
            ),
        ),
    )
    await harness.dp.feed_update(harness.bot, stranger_update)

    # Owner replying to an unrelated message must be silently ignored
    unrelated_update = Update(
        update_id=702,
        message=Message(
            message_id=702,
            date=datetime.now(),
            chat=Chat(id=harness.owner_id, type="private"),
            from_user=User(id=harness.owner_id, is_bot=False, first_name="Owner"),
            text="OK, noted",
            reply_to_message=Message(
                message_id=444444,
                date=datetime.now(),
                chat=Chat(id=harness.owner_id, type="private"),
                text="Old channel reminder",
            ),
        ),
    )
    await harness.dp.feed_update(harness.bot, unrelated_update)

    assert len([r for r in harness.session.requests if isinstance(r, SendMessage)]) == baseline_count


@pytest.mark.asyncio
async def test_uzbek_holding_reply_and_direct_answers_for_profile_questions(make_harness):
    harness = make_harness(
        auto_send=True,
        responses=[
            "Va alaykum assalom! Telegram bot, AI bot, userbot, veb-sayt va CRM xizmatlarimiz bor.",
            "Loyihalarimizni https://t.me/Jumanazarov_Coder va https://github.com/jumanazarov-coder da körishingiz mumkin.",
            ASK_OWNER_TOKEN,
        ],
        overrides={"debounce_seconds": 0.0},
    )
    harness.set_connection("conn_1")

    o1 = await harness.feed_business_message("slm nma xizmatlaringiz bor", from_id=5501, chat_id=5501, message_id=1)
    assert o1 == Outcome.sent
    o2 = await harness.feed_business_message("avval qanaqa loyihalar qilgansiz", from_id=5501, chat_id=5501, message_id=2)
    assert o2 == Outcome.sent
    # Verify Gemini received Uzbek language hint for both messages
    assert "Their latest message is in Uzbek." in harness.generator.calls[0]["user"]
    assert "Their latest message is in Uzbek." in harness.generator.calls[1]["user"]

    # Even if an ambiguous short Uzbek message triggers [[ASK_OWNER]], holding reply is Uzbek (not English)
    o3 = await harness.feed_business_message("kn qv?", from_id=5502, chat_id=5502, message_id=3)
    assert o3 == Outcome.asked_owner
    send_calls = [r for r in harness.session.requests if isinstance(r, SendMessage)]
    client_holding = next(r for r in send_calls if r.chat_id == 5502)
    assert client_holding.text == "Hozir aniq javobini tekşirib, sizga yozaman."
