"""Tests for 4x/week automatic SQLite DB backup (Mon/Wed/Fri/Sun 23:30 Asia/Tashkent) and /test_backup."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendDocument
from aiogram.types import Chat, Message, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.scheduler import DailyChannelScheduler
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


@pytest.mark.asyncio
async def test_auto_backup_cron_job_registered_and_sends_valid_snapshot_then_cleans_up(tmp_path: Path):
    db_file = tmp_path / "prod_queue.db"
    db = ContentQueueDB(db_path=db_file)
    with sqlite3.connect(db_file) as conn:
        conn.execute("UPDATE content_queue SET status = 'published' WHERE day_number <= 4")
        conn.commit()

    captured_temp_paths: list[Path] = []
    captured_stats: dict[str, int] = {}

    async def fake_send_document(**kwargs: Any) -> Any:
        doc = kwargs["document"]
        snap_path = Path(doc.path)
        assert snap_path.exists()
        captured_temp_paths.append(snap_path)
        captured_stats.update(db.validate_sqlite_backup_file(snap_path))
        return MagicMock(message_id=901)

    bot = MagicMock()
    bot.send_document = AsyncMock(side_effect=fake_send_document)
    bot.send_message = AsyncMock()

    scheduler = DailyChannelScheduler(bot=bot, assistant=MagicMock(), owner_id=5405236345, db=db)
    scheduler.start()
    try:
        jobs = {job.id: job for job in scheduler.scheduler.get_jobs()}
        assert "auto_db_backup_2330" in jobs
        bak_job = jobs["auto_db_backup_2330"]
        fields = {f.name: str(f) for f in bak_job.trigger.fields}
        assert fields["day_of_week"] == "mon,wed,fri,sun"
        assert fields["hour"] == "23"
        assert fields["minute"] == "30"
        assert str(bak_job.trigger.timezone) == "Asia/Tashkent"
    finally:
        scheduler.shutdown()

    ok, msg, data = await scheduler.run_auto_backup(manual=False)
    assert ok is True, msg
    assert data is not None
    assert re.match(r"^auto_backup_content_queue_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.db$", data["filename"])

    call_kwargs = bot.send_document.call_args.kwargs
    assert call_kwargs["chat_id"] == 5405236345
    assert call_kwargs["parse_mode"] == "HTML"
    caption = call_kwargs["caption"]
    assert "4" in caption and "26" in caption
    assert "/import_db" in caption

    # Snapshot was valid SQLite with exact counts
    assert captured_stats["cq_published"] == 4
    assert captured_stats["cq_pending"] == 26

    # Temp file and temp directory removed; primary DB untouched
    assert len(captured_temp_paths) == 1
    assert not captured_temp_paths[0].exists()
    assert not captured_temp_paths[0].parent.exists()
    assert db_file.exists()
    assert db.get_backup_stats()["cq_published"] == 4


@pytest.mark.asyncio
async def test_auto_backup_cleans_temp_file_even_on_send_failure(tmp_path: Path):
    db_file = tmp_path / "fail_case.db"
    db = ContentQueueDB(db_path=db_file)
    captured_paths: list[Path] = []

    async def failing_send_document(**kwargs: Any) -> Any:
        captured_paths.append(Path(kwargs["document"].path))
        raise RuntimeError("telegram network error")

    bot = MagicMock()
    bot.send_document = AsyncMock(side_effect=failing_send_document)
    bot.send_message = AsyncMock()

    scheduler = DailyChannelScheduler(bot=bot, assistant=MagicMock(), owner_id=5405236345, db=db)
    ok, msg, data = await scheduler.run_auto_backup(manual=False)
    assert ok is False
    assert data is None
    assert "telegram network error" in msg
    assert len(captured_paths) == 1
    assert not captured_paths[0].exists()
    assert not captured_paths[0].parent.exists()
    assert db_file.exists()
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_test_backup_command_owner_only_and_stranger_ignored(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    db = ContentQueueDB(db_path=tmp_path / "cmd_backup.db")
    session = RecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator())
    scheduler = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=settings.owner_id, db=db)

    dp = Dispatcher()
    dp.include_router(build_router(assistant, scheduler=scheduler, queue_db=db))

    stranger = User(id=77777777, is_bot=False, first_name="Stranger")
    stranger_chat = Chat(id=77777777, type="private")
    owner = User(id=settings.owner_id, is_bot=False, first_name="Owner")
    owner_chat = Chat(id=settings.owner_id, type="private")

    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=Message(
                message_id=10,
                date=datetime.now(),
                chat=stranger_chat,
                from_user=stranger,
                text="/test_backup",
            ),
        ),
    )
    assert len(session.requests) == 0

    await dp.feed_update(
        bot,
        Update(
            update_id=2,
            message=Message(
                message_id=11,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner,
                text="/test_backup",
            ),
        ),
    )
    docs = [r for r in session.requests if isinstance(r, SendDocument)]
    assert len(docs) == 1
    assert docs[0].chat_id == settings.owner_id
    assert re.match(
        r"^auto_backup_content_queue_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}\.db$",
        docs[0].document.filename or "",
    )
    assert "/import_db" in (docs[0].caption or "")
    assert not Path(docs[0].document.path).exists()
