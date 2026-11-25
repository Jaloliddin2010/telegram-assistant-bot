from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import CallbackQuery, Chat, Message, User

from assistant.config import Settings
from assistant.handlers import build_router
from assistant.prompts import (
    SKIP_TOKEN,
    build_channel_post_prompt,
    build_comment_reply_prompt,
)
from assistant.service import Assistant, Preview
from assistant.store import ChannelStore


def test_channel_store(tmp_path: Path):
    path = tmp_path / "channel.json"
    store = ChannelStore(path)
    assert store.channel_id is None
    assert store.notify_leads is False
    assert store.reply_comments is True

    store.set_channel("-100123456789")
    assert store.channel_id == "-100123456789"
    assert store.leads_channel_id is None

    store.add_pending_post("post1", "AI News", "Post content")
    pending = store.get_pending_post("post1")
    assert pending is not None
    assert pending["topic"] == "AI News"
    assert pending["text"] == "Post content"

    store.remove_pending_post("post1")
    assert store.get_pending_post("post1") is None

    # Reload from file
    store2 = ChannelStore(path)
    assert store2.channel_id == "-100123456789"


def test_prompts_builders():
    profile = "Jaloliddin, AI Engineer from Qo'shko'pir"
    sys_p, usr_p = build_channel_post_prompt(profile, "Sun'iy intellekt", "2026-11-25 10:00:00")
    assert "Jumanazarov" in sys_p
    assert "Sun'iy intellekt" in usr_p
    assert "Ö ö, Ğ ğ, Ş ş, Ç ç" in sys_p

    from assistant.prompts import build_image_prompt_for_topic
    img_sys, img_usr = build_image_prompt_for_topic("rules", "FastAPI RAG", "Post text")
    assert "Imagen 3" in img_sys
    assert "dark-mode" in img_sys
    assert "FastAPI RAG" in img_usr

    sys_c, usr_c = build_comment_reply_prompt(profile, "Post haqida", "Zo'r post!", "Ali")
    assert "Jaloliddin" in sys_c
    assert "Ali" in usr_c
    assert "Zo'r post!" in usr_c


@pytest.mark.asyncio
async def test_lead_notification_to_channel(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
        channel_id="-1009999999",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    generator = MagicMock()
    assistant = Assistant(settings, generator)
    assert assistant.channel_store.channel_id == "-1009999999"

    bot = AsyncMock()
    preview = Preview(
        connection_id="conn1",
        chat_id=123,
        chat_name="Mijoz Ali",
        language="uz",
        incoming="Salom, bot kerak",
        reply="Va alaykum assalom!",
    )
    from_user = MagicMock()
    from_user.username = "ali_client"
    from_user.id = 888

    assistant.channel_store.notify_leads = True
    await assistant._notify_lead(bot, preview, from_user)
    bot.send_message.assert_called_once()
    call_kwargs = bot.send_message.call_args.kwargs
    assert call_kwargs["chat_id"] == "5405236345"
    assert "@ali_client" in call_kwargs["text"]
    assert "Salom, bot kerak" in call_kwargs["text"]
    assert "Va alaykum assalom!" in call_kwargs["text"]


@pytest.mark.asyncio
async def test_channel_commands_and_posting(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    generator = MagicMock()
    generator.generate = AsyncMock(return_value="🔥 <b>Yangi AI Post</b>\n\nBu juda muhim post!")

    assistant = Assistant(settings, generator)
    router = build_router(assistant)
    bot = AsyncMock()

    # 1. /channel command
    msg_channel = AsyncMock(spec=Message)
    msg_channel.chat = MagicMock(type="private")
    msg_channel.from_user = MagicMock(id=5405236345)
    msg_channel.text = "/channel"

    # 2. /setchannel command
    chat_mock = MagicMock()
    chat_mock.id = -100123456789
    chat_mock.title = "Jaloliddin Tech"
    chat_mock.username = "jaloliddin_tech"
    bot.get_chat.return_value = chat_mock

    msg_setchannel = AsyncMock(spec=Message)
    msg_setchannel.chat = MagicMock(type="private")
    msg_setchannel.from_user = MagicMock(id=5405236345)
    msg_setchannel.text = "/setchannel @jaloliddin_tech"

    # 3. Test generate post
    post_text = await assistant.generate_channel_post("AI Kelajagi")
    assert "Yangi AI Post" in post_text

    # 4. Test generate comment reply
    generator.generate = AsyncMock(return_value="Rahmat, albatta yordam beramiz!")
    comment_reply = await assistant.generate_comment_reply("Post text", "Qoyil!", "Ali")
    assert comment_reply == "Rahmat, albatta yordam beramiz!"


def test_parse_target_chat():
    from assistant.handlers import parse_target_chat
    assert parse_target_chat("-1001234567890") == -1001234567890
    assert parse_target_chat("@mychannel") == "@mychannel"
    assert parse_target_chat("123456") == 123456


@pytest.mark.asyncio
async def test_send_to_channel_fallback():
    from assistant.handlers import send_to_channel
    bot = AsyncMock()
    bot.send_message.side_effect = [Exception("HTML parse error"), "success"]

    res = await send_to_channel(bot, "-100123456789", "Post text with <b>unclosed tag")
    assert bot.send_message.call_count == 2
    assert res == "success"


def test_schedule_store_operations(tmp_path: Path):
    from assistant.store import ScheduleStore
    sched_file = tmp_path / "schedule.json"
    store = ScheduleStore(sched_file)

    items = store.get_all()
    assert len(items) == 15
    assert items[0]["id"] == 1
    assert "27-noyabr" in items[0]["date_str"]

    nxt = store.get_next_pending()
    assert nxt is not None
    assert nxt["id"] == 1

    store.mark_published(1)
    nxt2 = store.get_next_pending()
    assert nxt2 is not None
    assert nxt2["id"] == 2

    store.mark_notified(2)
    item2 = store.get_by_id(2)
    assert item2["notified"] is True

    store.reset_schedule()
    nxt_reset = store.get_next_pending()
    assert nxt_reset["id"] == 1
    assert nxt_reset["published"] is False

