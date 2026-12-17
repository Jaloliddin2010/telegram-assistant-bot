"""Tests for /to_ig Instagram converter and /stats weekly statistics commands."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText, GetChatMemberCount, SendMessage
from aiogram.types import Chat, Message, MessageEntity, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.html_formatter import check_new_uzbek_alphabet_issues
from assistant.prompts import STYLE_AND_ALPHABET_RULES, build_instagram_prompt
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


class _MountedStatsSession(RecordingSession):
    def __init__(
        self,
        *,
        member_count: Optional[int] = 125,
        member_error: Optional[Exception] = None,
        fail_html_edit: bool = False,
    ) -> None:
        super().__init__()
        self.member_count = member_count
        self.member_error = member_error
        self.fail_html_edit = fail_html_edit

    async def make_request(self, bot: Bot, method: Any, timeout: Optional[int] = None) -> Any:
        if isinstance(method, GetChatMemberCount):
            self.requests.append(method)
            if self.member_error is not None:
                raise self.member_error
            return self.member_count

        if isinstance(method, EditMessageText):
            self.requests.append(method)
            if self.fail_html_edit and method.parse_mode == "HTML":
                raise TelegramBadRequest(method=method, message="Can't parse entities")
            chat = Chat(id=method.chat_id, type="private")
            return Message(
                message_id=method.message_id,
                date=datetime.now(),
                chat=chat,
                text=method.text,
            ).as_(bot)

        res = await super().make_request(bot, method, timeout=timeout)
        if isinstance(res, Message):
            return res.as_(bot)
        return res


def _make_app(
    tmp_path: Path,
    *,
    responses: Optional[list[Any]] = None,
    channel_id: str = "@Jumanazarov_Coder",
    session: Optional[_MountedStatsSession] = None,
) -> tuple[Bot, Dispatcher, Assistant, ContentQueueDB, _MountedStatsSession, FakeGenerator]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    data_dir = tmp_path / "data"
    profile_path = tmp_path / "profile.md"
    profile_path.write_text("# Men haqimda\nJaloliddin — AI muhandis.\n", encoding="utf-8")
    db = ContentQueueDB(tmp_path / "content_queue.db")
    settings = Settings(
        owner_id=123456,
        bot_token="123456789:ABCdefGHIjklMNOpqrsTUVwxyz",
        gemini_api_key="fake_key",
        auto_send=False,
        data_dir=data_dir,
        profile_path=profile_path,
        channel_id=channel_id,
    )
    gen = FakeGenerator(responses)
    sess = session or _MountedStatsSession()
    bot = Bot(token=settings.bot_token, session=sess)
    assistant = Assistant(settings, gen)
    dp = Dispatcher()
    dp.include_router(build_router(assistant, queue_db=db))
    return bot, dp, assistant, db, sess, gen


async def _send_cmd(
    dp: Dispatcher,
    bot: Bot,
    text: str,
    *,
    user_id: int = 123456,
    reply_to: Optional[Message] = None,
    msg_id: int = 50,
) -> None:
    user = User(id=user_id, is_bot=False, first_name="User")
    chat = Chat(id=user_id, type="private")
    cmd_len = len(text.split()[0])
    msg = Message(
        message_id=msg_id,
        date=datetime.now(),
        chat=chat,
        from_user=user,
        text=text,
        entities=[MessageEntity(type="bot_command", offset=0, length=cmd_len)],
        reply_to_message=reply_to,
    )
    await dp.feed_update(bot, Update(update_id=msg_id, message=msg))


def test_build_instagram_prompt_contains_brand_and_sections():
    sys_p, usr_p = build_instagram_prompt("Profil", "RAG chunking asoslari", "Qoidalar")
    assert STYLE_AND_ALPHABET_RULES in sys_p
    assert "@jumanazarov.coder" in sys_p
    assert "Reels ssenariysi (15–30 soniya)" in sys_p
    assert "Hook" in sys_p
    assert "Töliq kod va manbalar Telegram kanalda" in sys_p
    assert "Carousel rejasi (4 slayd)" in sys_p
    assert "Slayd 4" in sys_p
    assert "#ai_engineering #python #build_in_public" in sys_p
    assert "RAG chunking asoslari" in usr_p
    assert "@jumanazarov.coder" in usr_p


@pytest.mark.asyncio
async def test_generate_instagram_content_enforces_new_uzbek_alphabet(tmp_path: Path):
    legacy_reply = (
        "🎬 <b>Reels ssenariysi</b>\n"
        "• Hook: Oʻzbekcha chat botda charchadingizmi?\n"
        "• Gʻoya: shuningdek qisqa chunking ishlating.\n"
        "• CTA: To'liq kod va manbalar Telegram kanalda.\n\n"
        "#ai_engineering #python #build_in_public"
    )
    _, _, assistant, _, _, _ = _make_app(tmp_path, responses=[legacy_reply])
    out = await assistant.generate_instagram_content("RAG chunking")
    assert "Özbekça" in out
    assert "ğoya" in out.lower()
    assert "şuningdek" in out
    assert "Töliq" in out
    assert "ç" in out.lower()
    assert "#ai_engineering #python #build_in_public" in out
    assert check_new_uzbek_alphabet_issues(out) == []


@pytest.mark.asyncio
async def test_to_ig_command_inline_reply_empty_and_stranger(tmp_path: Path):
    ig_output = (
        "🎬 <b>Reels ssenariysi (15–30 soniya)</b>\n"
        "• Hook: O'zbekcha botda xato chiqyaptimi?\n"
        "• Asosiy nuqta: Chunking va overlap qo'shing.\n"
        "• CTA: To'liq kod va manbalar Telegram kanalda.\n\n"
        "🗂 <b>Carousel rejasi (4 slayd)</b>\n"
        "• Slayd 1: Muammo — uzun hujjat.\n"
        "• Slayd 2: Bo'laklash qoidasi.\n"
        "• Slayd 3: Overlap foydasi.\n"
        "• Slayd 4: Telegram kanalga o'ting.\n\n"
        "✍️ <b>Instagram caption</b>\n"
        "Qisqa amaliy yechim. #ai_engineering #python #build_in_public"
    )
    bot, dp, _, _, sess, gen = _make_app(tmp_path, responses=[ig_output, ig_output])

    # 1. Empty input -> usage hint, no Gemini call
    await _send_cmd(dp, bot, "/to_ig", msg_id=1)
    assert len(gen.calls) == 0
    sent_empty = [r for r in sess.requests if isinstance(r, SendMessage)]
    assert "/to_ig" in sent_empty[-1].text

    # 2. Stranger -> silently ignored, no Gemini call, no reply
    before_count = len(sess.requests)
    await _send_cmd(dp, bot, "/to_ig Maxfiy mavzu", user_id=999999, msg_id=2)
    assert len(gen.calls) == 0
    assert len(sess.requests) == before_count

    # 3. Inline topic -> edited message with New Uzbek HTML and no channel footer
    await _send_cmd(dp, bot, "/to_ig RAG chunking va overlap", msg_id=3)
    assert len(gen.calls) == 1
    assert "RAG chunking va overlap" in gen.calls[0]["user"]
    edits = [r for r in sess.requests if isinstance(r, EditMessageText)]
    assert edits
    final_inline = edits[-1].text
    assert "Özbekça" in final_inline
    assert "Töliq" in final_inline
    assert "qöşing" in final_inline
    assert "@ltzz_999" not in final_inline
    assert check_new_uzbek_alphabet_issues(final_inline) == []

    # 4. Reply to existing post -> uses replied text
    replied = Message(
        message_id=44,
        date=datetime.now(),
        chat=Chat(id=123456, type="private"),
        text="SQLite WAL rejimi va conn.backup() haqida post matni",
    )
    await _send_cmd(dp, bot, "/to_ig", reply_to=replied, msg_id=4)
    assert len(gen.calls) == 2
    assert "SQLite WAL rejimi" in gen.calls[1]["user"]


@pytest.mark.asyncio
async def test_to_ig_html_edit_failure_falls_back_to_plain_text(tmp_path: Path):
    sess = _MountedStatsSession(fail_html_edit=True)
    bot, dp, _, _, sess, _ = _make_app(
        tmp_path,
        responses=["🎬 <b>Reels</b>\nO'zbekcha qisqa ssenariy #ai_engineering #python #build_in_public"],
        session=sess,
    )
    await _send_cmd(dp, bot, "/to_ig FastAPI router", msg_id=10)
    plain_fallbacks = [r for r in sess.requests if isinstance(r, SendMessage) and r.parse_mode is None]
    assert plain_fallbacks
    assert "Özbekça" in plain_fallbacks[-1].text


def test_db_channel_stats_snapshots_and_weekly_stats(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "stats.db")
    tz = timezone(timedelta(hours=5))
    now_uz = datetime(2026, 12, 18, 22, 0, 0, tzinfo=tz)
    recent_str = (now_uz - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
    old_str = (now_uz - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S")

    # Content queue: 2 recent + 1 old published
    db.mark_published(1, published_at=recent_str)  # #ai_engineering
    db.mark_published(4, published_at=recent_str)  # #backend_notes
    db.mark_published(5, published_at=old_str)     # #pc_fix #backend_notes

    # Special post: 1 recent sent
    with db._get_connection() as conn:
        conn.execute(
            "UPDATE scheduled_special_posts SET is_sent = 1, status = 'sent', sent_at = ? WHERE target_date = '2026-12-16'",
            (recent_str,),
        )
        conn.execute(
            "UPDATE scheduled_special_posts SET is_sent = 1, status = 'sent', sent_at = ? WHERE target_date = '2026-12-10'",
            (old_str,),
        )
        conn.commit()

    # Weekly digest + items (1 recent, 1 old)
    db.record_weekly_digest(
        digest_number=1,
        title="AI Dayjest #01",
        content_html="<b>#01</b>",
        sources_ok=12,
        sources_total=18,
        source_mode="rss",
        status="published",
    )
    db.record_weekly_digest(
        digest_number=2,
        title="AI Dayjest #02",
        content_html="<b>#02</b>",
        sources_ok=14,
        sources_total=18,
        source_mode="rss",
        status="published",
    )
    with db._get_connection() as conn:
        conn.execute("UPDATE weekly_digests SET published_at = ? WHERE digest_number = 1", (old_str,))
        conn.execute("UPDATE weekly_digests SET published_at = ? WHERE digest_number = 2", (recent_str,))
        conn.execute(
            "INSERT INTO weekly_digest_items (digest_number, item_url, topic_norm, published_at) VALUES (?, ?, ?, ?)",
            (1, "https://example.com/old", "old item", old_str),
        )
        conn.execute(
            "INSERT INTO weekly_digest_items (digest_number, item_url, topic_norm, published_at) VALUES (?, ?, ?, ?)",
            (2, "https://example.com/new1", "new item 1", recent_str),
        )
        conn.execute(
            "INSERT INTO weekly_digest_items (digest_number, item_url, topic_norm, published_at) VALUES (?, ?, ?, ?)",
            (2, "https://example.com/new2", "new item 2", recent_str),
        )
        conn.commit()

    # Polls + Repo spotlight (recent)
    db.record_sent_poll(
        poll_key="quiz_1",
        poll_type="quiz",
        question="Q1?",
        options=["A", "B", "C", "D"],
        correct_option_id=0,
        explanation="Izoh",
    )
    db.record_sent_repo(
        repo_full_name="tiangolo/fastapi",
        url="https://github.com/tiangolo/fastapi",
        install_cmd="pip install fastapi",
    )
    with db._get_connection() as conn:
        conn.execute("UPDATE channel_polls SET sent_at = ?", (recent_str,))
        conn.execute("UPDATE repo_spotlights SET sent_at = ?", (recent_str,))
        conn.commit()

    # Real media news: 1 recent, 1 old
    db.record_sent_media_news(
        url="https://openai.com/news/recent-media",
        title="Recent Media News",
        source_name="OpenAI News",
        media_type="photo",
    )
    db.record_sent_media_news(
        url="https://openai.com/news/old-media",
        title="Old Media News",
        source_name="OpenAI News",
        media_type="message",
    )
    with db._get_connection() as conn:
        conn.execute(
            "UPDATE sent_media_news SET sent_at = ? WHERE original_url = ?",
            (recent_str, "https://openai.com/news/recent-media"),
        )
        conn.execute(
            "UPDATE sent_media_news SET sent_at = ? WHERE original_url = ?",
            (old_str, "https://openai.com/news/old-media"),
        )
        conn.commit()

    # Subscriber snapshots: day 1 -> first snapshot (delta None), day 2 -> +7, same-day update -> +10, day 3 -> -2
    s1 = db.record_subscriber_snapshot("@Jumanazarov_Coder", 100, stat_date="2026-12-16")
    assert s1["delta"] is None
    assert s1["previous_count"] is None

    s2 = db.record_subscriber_snapshot("@Jumanazarov_Coder", 107, stat_date="2026-12-17")
    assert s2["delta"] == 7
    assert s2["previous_count"] == 100

    s2_upd = db.record_subscriber_snapshot("@Jumanazarov_Coder", 110, stat_date="2026-12-17")
    assert s2_upd["delta"] == 10  # compares against 2026-12-16 (100), not itself

    s3 = db.record_subscriber_snapshot("@Jumanazarov_Coder", 108, stat_date="2026-12-18")
    assert s3["delta"] == -2

    # Unrelated channel does not pollute delta
    s_other = db.record_subscriber_snapshot("@Other_Channel", 50, stat_date="2026-12-19")
    assert s_other["delta"] is None

    stats = db.get_weekly_stats(days=7, now_dt=now_uz)
    assert stats["cq_7d"] == 2
    assert stats["cq_total"] == 3
    assert stats["sp_7d"] == 1
    assert stats["sp_total"] == 2
    assert stats["posts_7d"] == 3
    assert stats["posts_total"] == 5
    assert stats["digests_7d"] == 1
    assert stats["digests_total"] == 2
    assert stats["digest_items_7d"] == 2
    assert stats["digest_items_total"] == 3
    assert stats["cp_7d"] == 1
    assert stats["cp_total"] == 1
    assert stats["rs_7d"] == 1
    assert stats["rs_total"] == 1
    assert stats["media_news_7d"] == 1
    assert stats["media_news_total"] == 2
    assert stats["top_tags_scope"] == "7d"
    assert len(stats["top_tags"]) == 5
    tag_names = {t for t, _ in stats["top_tags"]}
    assert "#ai_engineering" in tag_names
    assert "#ai_digest" in tag_names


@pytest.mark.asyncio
async def test_stats_command_growth_fallback_unconfigured_and_stranger(tmp_path: Path):
    # 1. With live subscriber count and previous day snapshot (+5)
    sess = _MountedStatsSession(member_count=125)
    bot, dp, _, db, sess, _ = _make_app(tmp_path, session=sess)
    yesterday = (datetime.now(timezone(timedelta(hours=5))) - timedelta(days=1)).strftime("%Y-%m-%d")
    db.record_subscriber_snapshot("@Jumanazarov_Coder", 120, stat_date=yesterday)
    db.mark_published(1)  # #ai_engineering
    db.record_sent_media_news(
        url="https://openai.com/news/sample",
        title="Sample Media News",
        source_name="OpenAI News",
        media_type="photo",
    )

    # Stranger silently ignored
    await _send_cmd(dp, bot, "/stats", user_id=777777, msg_id=20)
    assert not [r for r in sess.requests if isinstance(r, SendMessage)]

    await _send_cmd(dp, bot, "/stats", msg_id=21)
    sent = [r for r in sess.requests if isinstance(r, SendMessage)]
    assert sent
    txt = sent[-1].text
    assert "Haftalik Kanal Statistikasi" in txt
    assert "125" in txt
    assert "+5" in txt
    assert "#ai_engineering" in txt
    assert "Real media yangiliklar" in txt
    assert "<b>1</b> ta (umumiy: <b>1</b>)" in txt
    assert check_new_uzbek_alphabet_issues(txt) == []

    # 2. API permission error -> graceful fallback using saved snapshot
    err_sess = _MountedStatsSession(
        member_error=TelegramBadRequest(
            method=GetChatMemberCount(chat_id="@Jumanazarov_Coder"),
            message="Not enough rights",
        )
    )
    bot2 = Bot(token="123456789:ABCdefGHIjklMNOpqrsTUVwxyz", session=err_sess)
    await dp.feed_update(
        bot2,
        Update(
            update_id=22,
            message=Message(
                message_id=22,
                date=datetime.now(),
                chat=Chat(id=123456, type="private"),
                from_user=User(id=123456, is_bot=False, first_name="Owner"),
                text="/stats",
                entities=[MessageEntity(type="bot_command", offset=0, length=6)],
            ),
        ),
    )
    sent_err = [r for r in err_sess.requests if isinstance(r, SendMessage)]
    assert sent_err
    assert "Hozirça olib bölmadi" in sent_err[-1].text
    assert "125" in sent_err[-1].text

    # 3. Unconfigured channel -> clear /setchannel message
    bot3, dp3, _, _, sess3, _ = _make_app(tmp_path / "nochan", channel_id="")
    await _send_cmd(dp3, bot3, "/stats", msg_id=23)
    sent_nc = [r for r in sess3.requests if isinstance(r, SendMessage)]
    assert sent_nc
    assert "Kanal ulanmagan" in sent_nc[-1].text
