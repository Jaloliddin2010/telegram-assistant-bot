"""Tests for December 2026 23:00 automatic direct publishing, one-click copy blocks, and duplicate control."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB, SPECIAL_DECEMBER_2026_POSTS
from assistant.handlers import build_router
from assistant.html_formatter import (
    SPECIAL_FOOTER_HTML,
    check_new_uzbek_alphabet_issues,
    count_emojis,
    extract_python_code_blocks,
    format_python_code_block,
    to_new_uzbek_alphabet,
    validate_special_post_html,
    validate_unified_brand_post,
)
from assistant.prompts import build_special_channel_post_prompt
from assistant.scheduler import DailyChannelScheduler
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


def test_python_code_block_escaping_and_one_click_tags():
    raw_code = 'def check(a, b, **kwargs):\n    return a < 10 and b > 0 & 1'
    block = format_python_code_block(raw_code)
    assert block.startswith('<pre><code class="language-python">')
    assert block.endswith('</code></pre>')
    assert 'a &lt; 10 and b &gt; 0 &amp; 1' in block
    assert '**kwargs' in block


def test_validate_special_post_html_code_and_article():
    raw_code_post = (
        "⚡️ **Test sarlavha**\n\n"
        "🧠 Oddiy misol `os.getenv` bilan:\n"
        "— 💻 Muhit özgaruvçisini olib tekşiramiz\n"
        "— ⚙️ Xavfsiz çegarani nazorat qilamiz\n\n"
        "```python\n"
        "import os\n\n"
        "def run_check(limit: int) -> bool:\n"
        "    if limit > 0 and limit < 100:\n"
        "        return True\n"
        "    return False\n"
        "```\n\n"
        "📌 Kiçik va aniq yeçim!\n"
        "Fikringiz bormi? 👇"
    )
    ok, html_out, issues = validate_special_post_html(raw_code_post, post_type="code")
    assert ok is True, f"Unexpected issues: {issues}"
    assert '<pre><code class="language-python">' in html_out
    assert "limit &gt; 0 and limit &lt; 100:" in html_out
    assert "<code>os.getenv</code>" in html_out
    assert "#ai_engineering" in html_out
    assert "#python" in html_out
    assert "#build_in_public" in html_out
    assert SPECIAL_FOOTER_HTML in html_out


def test_validate_special_post_rejects_missing_code_and_banned_fiction():
    no_code = "Bu postda kod yo'q.\n\n#ai_engineering #python #build_in_public"
    ok1, _, iss1 = validate_special_post_html(no_code, post_type="code")
    assert ok1 is False
    assert any("language-python" in i for i in iss1)

    fake_story = "Kecha Yevropa qonuni bo‘yicha katta loyiha qildim.\n\n#ai_engineering #python #build_in_public"
    ok2, _, iss2 = validate_special_post_html(fake_story, post_type="article")
    assert ok2 is False
    assert any("uydirma" in i for i in iss2)


def test_special_december_posts_seeded_and_runnable(tmp_path: Path):
    db_file = tmp_path / "special_test.db"
    db = ContentQueueDB(db_path=db_file)

    specials = db.get_all_special_posts()
    expected_dates = [
        "2026-12-10", "2026-12-12", "2026-12-14", "2026-12-16",
        "2026-12-18", "2026-12-20", "2026-12-22", "2026-12-24",
        "2026-12-26", "2026-12-28", "2026-12-30",
    ]
    assert len(specials) == 11
    assert [row["target_date"] for row in specials] == expected_dates
    assert len(SPECIAL_DECEMBER_2026_POSTS) == 11

    # Verify all 11 fallbacks validate and all 5 code snippets run cleanly
    for row in specials:
        ok, html_out, iss = validate_special_post_html(
            row["fallback_html"],
            post_type=row["post_type"],
        )
        assert ok is True, f"{row['target_date']} failed: {iss}"
        if row["post_type"] == "code":
            blocks = extract_python_code_blocks(html_out)
            assert len(blocks) == 1
            ns = {"__name__": "__main__"}
            exec(compile(blocks[0], row["target_date"], "exec"), ns, ns)


def test_special_db_atomic_duplicate_guards(tmp_path: Path):
    db = ContentQueueDB(db_path=tmp_path / "dup.db")

    # Generation claim succeeds once, fails second time
    first_claim = db.claim_special_post_for_generation("2026-12-10")
    assert first_claim is not None
    assert first_claim["is_generated"] == 1

    second_claim = db.claim_special_post_for_generation("2026-12-10")
    assert second_claim is None

    # Send claim succeeds once, fails second time
    send1 = db.claim_special_post_for_send("2026-12-10")
    assert send1 is not None
    assert send1["is_sent"] == 1

    send2 = db.claim_special_post_for_send("2026-12-10")
    assert send2 is None


def test_special_prompt_builder():
    sys_p, usr_p = build_special_channel_post_prompt(
        profile="Jaloliddin, AI Engineer",
        topic=".env dan o'qish",
        post_type="code",
        target_date="2026-12-10",
    )
    assert "@Jumanazarov_Coder" in sys_p
    assert '<pre><code class="language-python">' in sys_p
    assert "#ai_engineering #python #build_in_public" in sys_p
    assert "@ltzz_999" in sys_p
    assert "2026-12-10" in usr_p
    assert "code" in usr_p


@pytest.mark.asyncio
async def test_scheduler_2300_auto_publish_and_duplicate_block(tmp_path: Path):
    db = ContentQueueDB(db_path=tmp_path / "auto2300.db")

    sent_channel_msg = MagicMock()
    sent_channel_msg.message_id = 777
    sent_channel_msg.chat = MagicMock(username="Jumanazarov_Coder")

    bot = MagicMock()
    bot.send_message = AsyncMock(side_effect=[sent_channel_msg, MagicMock()])

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_special_channel_post = AsyncMock(
        return_value=(
            "<b>⚡️ .env orqali sozlaş</b>\n\n"
            "🧠 Oddiy misol:\n"
            "— 💻 Kalitni kodga yozmaymiz\n"
            "— ⚙️ Muhitdan öqiymiz\n\n"
            '<pre><code class="language-python">import os\n\ndef load_cfg():\n'
            '    key = os.getenv("KEY", "")\n    return len(key) > 0\n'
            'print(load_cfg())</code></pre>\n\n'
            "📌 Barqaror yeçim!\n"
            "Savol bormi? 👇\n\n"
            "#ai_engineering #python #build_in_public"
        )
    )

    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)

    # 1. Non-scheduled date does nothing
    ok_skip, _, _ = await scheduler.trigger_special_post(target_date="2026-12-11")
    assert ok_skip is False
    bot.send_message.assert_not_called()

    # 2. Scheduled date publishes DIRECTLY to channel without asking owner for confirmation
    ok_gen, msg_gen, data_gen = await scheduler.trigger_special_post(target_date="2026-12-10")
    assert ok_gen is True
    assert data_gen is not None
    assert data_gen["source"] == "gemini"
    assert data_gen["post_link"] == "https://t.me/Jumanazarov_Coder/777"
    assert bot.send_message.call_count == 2

    # First call: direct publish to @Jumanazarov_Coder (no confirmation buttons)
    chan_kwargs = bot.send_message.call_args_list[0].kwargs
    assert chan_kwargs["chat_id"] == "@Jumanazarov_Coder"
    assert chan_kwargs["parse_mode"] == "HTML"
    assert chan_kwargs["link_preview_options"].is_disabled is True
    assert "reply_markup" not in chan_kwargs
    assert '<pre><code class="language-python">' in chan_kwargs["text"]

    # Second call: short notification to owner with link, NO approval buttons
    notify_kwargs = bot.send_message.call_args_list[1].kwargs
    assert notify_kwargs["chat_id"] == 5405236345
    assert notify_kwargs["parse_mode"] == "HTML"
    assert notify_kwargs["link_preview_options"].is_disabled is True
    assert "reply_markup" not in notify_kwargs
    assert "https://t.me/Jumanazarov_Coder/777" in notify_kwargs["text"]
    assert "is_sent=1" in notify_kwargs["text"]

    # DB state reflects sent without awaiting confirmation
    db_row = db.get_special_post_by_date("2026-12-10")
    assert db_row["is_generated"] == 1
    assert db_row["is_sent"] == 1
    assert db_row["status"] == "sent"
    assert db_row["sent_at"] is not None

    # 3. Duplicate trigger on same date is strictly blocked
    ok_dup, msg_dup, _ = await scheduler.trigger_special_post(target_date="2026-12-10")
    assert ok_dup is False
    assert "Dublikat" in msg_dup
    assert bot.send_message.call_count == 2

    # 4. Also blocked via manual publish if already sent
    ok_pub2, _, _ = await scheduler.approve_and_publish_special_post("2026-12-10")
    assert ok_pub2 is False
    assert bot.send_message.call_count == 2


@pytest.mark.asyncio
async def test_scheduler_2300_fallback_and_default_channel_and_rollback(tmp_path: Path):
    db = ContentQueueDB(db_path=tmp_path / "fallback2300.db")

    # Channel unset in store -> still publishes cleanly to @Jumanazarov_Coder using fallback
    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 888
    sent_msg.chat = MagicMock(username="Jumanazarov_Coder")
    bot.send_message = AsyncMock(side_effect=[sent_msg, MagicMock()])

    assistant = MagicMock()
    assistant.channel_store.channel_id = None
    assistant.generate_special_channel_post = AsyncMock(side_effect=RuntimeError("Gemini offline"))

    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)
    ok, _, data = await scheduler.trigger_special_post(target_date="2026-12-14")
    assert ok is True
    assert data["source"] == "fallback"
    assert bot.send_message.call_args_list[0].kwargs["chat_id"] == "@Jumanazarov_Coder"
    assert '<pre><code class="language-python">' in bot.send_message.call_args_list[0].kwargs["text"]
    assert db.get_special_post_by_date("2026-12-14")["is_sent"] == 1

    # Simulate send failure -> rolls back is_sent=0 and notifies owner
    bot_fail = MagicMock()
    bot_fail.send_message = AsyncMock(side_effect=[RuntimeError("Telegram timeout"), MagicMock()])
    sched_fail = DailyChannelScheduler(bot=bot_fail, assistant=assistant, owner_id=5405236345, db=db)
    ok_fail, err_msg, _ = await sched_fail.trigger_special_post(target_date="2026-12-18")
    assert ok_fail is False
    assert "Telegram timeout" in err_msg
    failed_row = db.get_special_post_by_date("2026-12-18")
    assert failed_row["is_sent"] == 0
    assert failed_row["status"] == "failed"


@pytest.mark.asyncio
async def test_scheduler_registers_both_2000_and_2300_jobs(tmp_path: Path):
    db = ContentQueueDB(db_path=tmp_path / "jobs.db")
    bot = MagicMock()
    assistant = MagicMock()
    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)

    scheduler.start()
    try:
        jobs = {job.id: job for job in scheduler.scheduler.get_jobs()}
        assert "daily_channel_post_2000" in jobs
        assert "daily_channel_post_2222" not in jobs
        assert "december_special_post_2300" in jobs

        daily_fields = {f.name: str(f) for f in jobs["daily_channel_post_2000"].trigger.fields}
        special_fields = {f.name: str(f) for f in jobs["december_special_post_2300"].trigger.fields}
        assert daily_fields["hour"] == "20" and daily_fields["minute"] == "0"
        assert special_fields["hour"] == "23" and special_fields["minute"] == "0"
    finally:
        scheduler.shutdown()


@pytest.mark.asyncio
async def test_special_commands_and_hitl_callback_router(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
        channel_id="-1002343989996",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    db = ContentQueueDB(db_path=tmp_path / "router_special.db")
    session = RecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator(responses=["bad unformatted post"]))
    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=settings.owner_id, db=db)

    dp = Dispatcher()
    dp.include_router(build_router(assistant, scheduler=scheduler, queue_db=db))

    owner_user = User(id=settings.owner_id, is_bot=False, first_name="Jaloliddin")
    owner_chat = Chat(id=settings.owner_id, type="private")

    # 1. /special command lists 11 December dates
    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=Message(
                message_id=10,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner_user,
                text="/special",
            ),
        ),
    )
    sent_special = [r for r in session.requests if isinstance(r, SendMessage)]
    assert len(sent_special) == 1
    assert "2026-12-10" in sent_special[0].text
    assert "2026-12-30" in sent_special[0].text

    # 2. /preview_special 2026-12-10 generates fallback (since FakeGenerator output lacked code block)
    await dp.feed_update(
        bot,
        Update(
            update_id=2,
            message=Message(
                message_id=11,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner_user,
                text="/preview_special 2026-12-10",
            ),
        ),
    )
    sent_all = [r for r in session.requests if isinstance(r, SendMessage)]
    preview_msg = sent_all[-1]
    assert '<pre><code class="language-python">' in preview_msg.text
    assert preview_msg.link_preview_options.is_disabled is True

    # Manual preview must NOT lock out 23:00 generation unless published
    row_before = db.get_special_post_by_date("2026-12-10")
    assert row_before["is_generated"] == 0

    # 3. Simulate owner clicking "✅ Kanalga chiqarish" (special:pub:2026-12-10)
    await dp.feed_update(
        bot,
        Update(
            update_id=3,
            callback_query=CallbackQuery(
                id="cb1",
                from_user=owner_user,
                chat_instance="ci1",
                data="special:pub:2026-12-10",
                message=Message(
                    message_id=12,
                    date=datetime.now(),
                    chat=owner_chat,
                    text=preview_msg.text,
                ).as_(bot),
            ),
        ),
    )
    channel_sends = [
        r for r in session.requests
        if isinstance(r, SendMessage) and str(r.chat_id) == "-1002343989996"
    ]
    assert len(channel_sends) == 1
    assert '<pre><code class="language-python">' in channel_sends[0].text
    assert db.get_special_post_by_date("2026-12-10")["is_sent"] == 1
    assert any(isinstance(r, EditMessageText) for r in session.requests)


def test_new_uzbek_alphabet_conversion_and_tech_preservation():
    raw = (
        "O‘zbekcha matnda bash, powershell, cache, schema va branchda muammo bo‘lsa, "
        "LOGLARNI O‘QISH hamda Ma'lumot tizimi uchun https://github.com/jumanazarov-coder ni oching. "
        "Shuningdek: Чатбот ва лойиҳалар."
    )
    converted = to_new_uzbek_alphabet(raw)
    assert "Özbekça" in converted
    assert "bölsa" in converted
    assert "LOGLARNI ÖQIŞ" in converted
    assert "Maʼlumot" in converted
    assert "Şuningdek" in converted
    assert "Çatbot va loyihalar" in converted
    # Technical English terms & URL stay untouched
    assert "bash" in converted
    assert "powershell" in converted
    assert "cache" in converted
    assert "schema" in converted
    assert "branchda" in converted
    assert "https://github.com/jumanazarov-coder" in converted
    assert check_new_uzbek_alphabet_issues(converted) == []


def test_unified_brand_post_requires_five_emojis_and_code_block():
    few_emojis = (
        "⚡️ <b>Qisqa sarlavha</b>\n\n"
        "🧠 Ozgina matn bilan misol.\n\n"
        '<pre><code class="language-python">print("ok")</code></pre>\n\n'
        "#ai_engineering #python #build_in_public"
    )
    ok_low, _, iss_low = validate_unified_brand_post(few_emojis)
    assert ok_low is False
    assert any("stiker" in i for i in iss_low)

    valid_post = (
        "⚡️ <b>Töliq brend posti</b>\n\n"
        "🧠 Asosiy tahlil va faktlar:\n"
        "— 💻 Birinçi qadam aniq\n"
        "— ⚙️ Ikkinçi qadam barqaror\n\n"
        '<pre><code class="language-python">def ping(service: str) -> dict:\n'
        '    status = "ok"\n'
        '    return {"service": service, "status": status}\n'
        'print(ping("api"))</code></pre>\n\n'
        "📌 Xulosa: tartibli kod!\n"
        "👇 Siz qanday qöllasiz?\n\n"
        "#ai_engineering #python #build_in_public"
    )
    ok_good, html_good, iss_good = validate_unified_brand_post(valid_post)
    assert ok_good is True, f"Unexpected issues: {iss_good}"
    assert count_emojis(html_good) >= 5
    assert check_new_uzbek_alphabet_issues(html_good) == []
    assert '<pre><code class="language-python">' in html_good
    assert "Töliq brend posti" in html_good


@pytest.mark.asyncio
async def test_existing_db_progress_preserved_and_resumes_from_day_17(tmp_path: Path):
    db_file = tmp_path / "legacy_progress.db"
    # Seed initial schema then rewind it to look like #01-#16 were published at 22:22
    ContentQueueDB(db_path=db_file)

    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "UPDATE content_queue SET status = 'published', scheduled_time = '22:22', "
            "published_at = '2026-12-12 22:22:00' WHERE day_number <= 16"
        )
        conn.execute(
            "UPDATE content_queue SET status = 'pending', scheduled_time = '22:22', "
            "published_at = NULL WHERE day_number >= 17"
        )
        conn.execute(
            "UPDATE content_queue SET topic = 'Loglarni o‘qish odati: xatoni topish' "
            "WHERE day_number = 17"
        )
        conn.execute(
            "UPDATE scheduled_special_posts SET is_sent = 1, is_generated = 1, status = 'sent' "
            "WHERE target_date IN ('2026-12-10', '2026-12-12')"
        )
        conn.commit()

    # Re-open DB (triggers non-destructive migration to 20:00 & New Uzbek Latin)
    upgraded_db = ContentQueueDB(db_path=db_file)

    published_days = [
        r["day_number"] for r in upgraded_db.get_all() if r["status"] == "published"
    ]
    assert published_days == list(range(1, 17))

    next_row = upgraded_db.get_next_pending()
    assert next_row is not None
    assert next_row["day_number"] == 17
    assert next_row["scheduled_time"] == "20:00"
    assert check_new_uzbek_alphabet_issues(next_row["topic"]) == []

    sent_special = upgraded_db.get_special_post_by_date("2026-12-10")
    pending_special = upgraded_db.get_special_post_by_date("2026-12-14")
    assert sent_special["is_sent"] == 1
    assert pending_special["is_sent"] == 0
    assert pending_special["scheduled_time"] == "23:00"

    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 1700
    bot.send_message = AsyncMock(return_value=sent_msg)

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_channel_post = AsyncMock(
        return_value=(
            "<b>⚡️ #17 Loglarni öqiş odati</b>\n\n"
            "🧠 Taxmin qiliş örniga faktga tayanamiz:\n"
            "— 💻 Xato qatorini aniq köramiz\n"
            "— ⚙️ Python traceback orqali tekşiramiz\n\n"
            '<pre><code class="language-python">import logging\n\n'
            'logging.basicConfig(level=logging.INFO)\n'
            'logging.info("Server ishga tushdi")\n</code></pre>\n\n'
            "📌 Amaliy odat: avval log, söng yeçim!\n"
            "👇 Siz qaysi loggerʼdan foydalanasiz?\n\n"
            "#ai_engineering #python #build_in_public"
        )
    )

    scheduler = DailyChannelScheduler(
        bot=bot,
        assistant=assistant,
        owner_id=5405236345,
        db=upgraded_db,
    )
    ok, msg, data = await scheduler.publish_next()
    assert ok is True, msg
    assert "#17" in msg
    assert data is not None
    assert data["day_number"] == 17
    assert data["source"] == "gemini"

    updated_17 = upgraded_db.get_by_day(17)
    assert updated_17["status"] == "published"
    assert upgraded_db.get_next_pending()["day_number"] == 18
    chan_text = bot.send_message.call_args_list[0].kwargs["text"]
    assert '<pre><code class="language-python">' in chan_text
    assert count_emojis(chan_text) >= 5
    assert check_new_uzbek_alphabet_issues(chan_text) == []
