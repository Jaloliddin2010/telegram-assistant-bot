"""Tests for 'AI Portfolio: 20 ta ğoya' DB seeding, prompt, Tue/Thu 18:30 scheduler, catch-up, and commands."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.prompts import STYLE_AND_ALPHABET_RULES, build_portfolio_idea_prompt
from assistant.scheduler import TZ_TASHKENT, DailyChannelScheduler
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


class _MountedRecordingSession(RecordingSession):
    async def make_request(self, bot, method, timeout=None):
        res = await super().make_request(bot, method, timeout=timeout)
        if isinstance(res, Message):
            return res.as_(bot)
        return res


def test_portfolio_ideas_seed_idempotency_and_lifecycle(tmp_path: Path):
    db_file = tmp_path / "ideas.db"
    db = ContentQueueDB(db_file)

    ideas = db.list_ideas()
    assert len(ideas) == 20
    assert ideas[0]["num"] == 1
    assert "Cybersecurity Threat Detector" in ideas[0]["title"]
    assert ideas[-1]["num"] == 20
    assert "Autonomous Research Crew" in ideas[-1]["title"]
    assert all(item["status"] == "pending" for item in ideas)

    first = db.get_next_idea()
    assert first is not None and first["num"] == 1
    db.mark_idea_published(first["id"], post_date="2026-12-22")

    # Re-opening / re-seeding must NOT duplicate rows or reset published status
    db2 = ContentQueueDB(db_file)
    assert db2.seed_portfolio_ideas() == 0
    ideas2 = db2.list_ideas()
    assert len(ideas2) == 20
    assert ideas2[0]["status"] == "published"
    assert db2.has_portfolio_idea_for_date("2026-12-22") is True
    next_idea = db2.get_next_idea()
    assert next_idea is not None and next_idea["num"] == 2


def test_build_portfolio_idea_prompt_rules_and_ctas(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "prompt.db")
    idea = db.get_next_idea()
    assert idea is not None
    sys_p, usr_p = build_portfolio_idea_prompt("Profil", idea)

    assert STYLE_AND_ALPHABET_RULES in sys_p
    assert "Bu hali qilinmagan ğoya / kontsept (Build in Public)" in sys_p
    assert "Şulardan qaysi birini birinçi yasab köray? Izohda raqamini yozing" in sys_p
    assert "Agar biznesingizga şunday yeçim kerak bölsa — yozing!" in sys_p
    assert "Cybersecurity Threat Detector" in usr_p
    assert "#1/20" in usr_p


@pytest.mark.asyncio
async def test_scheduler_registers_tue_thu_1830_portfolio_idea_job(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "sched.db")
    sched = DailyChannelScheduler(
        bot=MagicMock(),
        assistant=MagicMock(),
        owner_id=5405236345,
        db=db,
    )
    sched.start()
    try:
        jobs = {job.id: job for job in sched.scheduler.get_jobs()}
        assert "portfolio_idea_tue_thu_1830" in jobs
        fields = {f.name: str(f) for f in jobs["portfolio_idea_tue_thu_1830"].trigger.fields}
        assert fields["day_of_week"] == "tue,thu"
        assert fields["hour"] == "18"
        assert fields["minute"] == "30"
    finally:
        sched.shutdown()


@pytest.mark.asyncio
async def test_publish_next_idea_gemini_fallback_and_dedup(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "pub.db")
    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 777
    bot.send_message = AsyncMock(return_value=sent_msg)

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_portfolio_idea_post = AsyncMock(
        return_value=(
            "💡 <b>AI Portfolio — #1/20: Cybersecurity Threat Detector</b>\n\n"
            "Bu hali qilinmagan ğoya / kontsept (Build in Public).\n"
            "Şulardan qaysi birini birinçi yasab köray? Izohda raqamini yozing 👇\n"
            "Agar biznesingizga şunday yeçim kerak bölsa — yozing!"
        )
    )
    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)

    ok1, _, data1 = await sched.publish_next_idea(
        use_ai=True,
        only_if_not_posted_today=True,
        target_date_str="2026-12-22",
    )
    assert ok1 is True and data1 is not None
    assert data1["num"] == 1 and data1["source"] == "gemini"

    # Same-day duplicate blocked
    ok_dup, _, _ = await sched.publish_next_idea(
        use_ai=True,
        only_if_not_posted_today=True,
        target_date_str="2026-12-22",
    )
    assert ok_dup is False

    # Gemini failure falls back cleanly and publishes idea #2
    assistant.generate_portfolio_idea_post = AsyncMock(side_effect=RuntimeError("API down"))
    ok2, _, data2 = await sched.publish_next_idea(
        use_ai=True,
        only_if_not_posted_today=True,
        target_date_str="2026-12-24",
    )
    assert ok2 is True and data2 is not None
    assert data2["num"] == 2 and data2["source"] == "fallback"
    assert "Bu hali qilinmagan ğoya / kontsept (Build in Public)" in data2["html"]
    assert "Şulardan qaysi birini birinçi yasab köray?" in data2["html"]
    assert "Agar biznesingizga şunday yeçim kerak bölsa — yozing!" in data2["html"]


@pytest.mark.asyncio
async def test_catch_up_publishes_missed_tue_thu_idea_and_skips_other_days(tmp_path: Path):
    db = ContentQueueDB(tmp_path / "catchup_ideas.db")
    # Pre-mark daily and special so only portfolio idea catch-up fires in assertions
    db.set_meta("last_daily_post_date", "2026-12-22")
    import sqlite3
    with sqlite3.connect(str(db.db_path)) as conn:
        conn.execute("UPDATE scheduled_special_posts SET status = 'skipped'")
        conn.commit()

    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 301
    bot.send_message = AsyncMock(return_value=sent_msg)

    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_portfolio_idea_post = AsyncMock(return_value="")
    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=5405236345, db=db)

    # Tuesday 2026-12-22 18:10 -> not yet 18:30, nothing published
    tue_before = datetime(2026, 12, 22, 18, 10, 0, tzinfo=TZ_TASHKENT)
    r_before = await sched.catch_up_missed_posts(now=tue_before, use_ai=False)
    assert r_before["idea_published"] is False

    # Tuesday 2026-12-22 19:00 -> missed 18:30, catches up idea #1
    tue_after = datetime(2026, 12, 22, 19, 0, 0, tzinfo=TZ_TASHKENT)
    r_after = await sched.catch_up_missed_posts(now=tue_after, use_ai=False)
    assert r_after["idea_published"] is True
    assert r_after["idea_target_date"] == "2026-12-22"

    # Wednesday 2026-12-23 10:00 -> yesterday (Tue) already published, no duplicate
    wed_morning = datetime(2026, 12, 23, 10, 0, 0, tzinfo=TZ_TASHKENT)
    db.set_meta("last_daily_post_date", "2026-12-22")
    r_wed = await sched.catch_up_missed_posts(now=wed_morning, use_ai=False)
    assert r_wed["idea_published"] is False


@pytest.mark.asyncio
async def test_ideas_and_idea_now_commands_owner_only(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
        channel_id="-1002343989996",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")
    db = ContentQueueDB(tmp_path / "cmd_ideas.db")
    gen = FakeGenerator(responses=["💡 <b>AI Portfolio — #1/20</b>\n\nBuild in Public kontsept."])
    assistant = Assistant(settings, gen, db=db)

    session = _MountedRecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=settings.owner_id, db=db)
    dp = Dispatcher()
    dp.include_router(build_router(assistant, scheduler=sched, queue_db=db))

    # 1. /ideas shows all 20 items with ⏳
    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=Message(
                message_id=1,
                date=datetime.now(),
                chat=Chat(id=settings.owner_id, type="private"),
                from_user=User(id=settings.owner_id, is_bot=False, first_name="Owner"),
                text="/ideas",
            ),
        ),
    )
    sent = [r for r in session.requests if isinstance(r, SendMessage)]
    assert "0/20" in sent[-1].text
    assert "#1." in sent[-1].text and "#20." in sent[-1].text
    assert "⏳" in sent[-1].text

    # 2. /idea_now publishes idea #1 to channel
    await dp.feed_update(
        bot,
        Update(
            update_id=2,
            message=Message(
                message_id=2,
                date=datetime.now(),
                chat=Chat(id=settings.owner_id, type="private"),
                from_user=User(id=settings.owner_id, is_bot=False, first_name="Owner"),
                text="/idea_now",
            ),
        ),
    )
    assert db.list_ideas()[0]["status"] == "published"
    assert any(r.chat_id == "-1002343989996" for r in session.requests if isinstance(r, SendMessage))

    # 3. Stranger calling /ideas or /idea_now is ignored
    before_count = len([r for r in session.requests if isinstance(r, SendMessage)])
    await dp.feed_update(
        bot,
        Update(
            update_id=3,
            message=Message(
                message_id=3,
                date=datetime.now(),
                chat=Chat(id=999999, type="private"),
                from_user=User(id=999999, is_bot=False, first_name="Stranger"),
                text="/idea_now",
            ),
        ),
    )
    assert len([r for r in session.requests if isinstance(r, SendMessage)]) == before_count
