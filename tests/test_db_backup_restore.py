"""Tests for /export_db and /import_db SQLite backup, validation, restore, and admin security."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendDocument, SendMessage
from aiogram.types import Chat, Document, Message, Update, User

from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.service import Assistant
from tests.conftest import FakeGenerator, RecordingSession


def test_db_backup_validate_and_restore_lifecycle(tmp_path: Path):
    source_db = ContentQueueDB(db_path=tmp_path / "source.db")
    source_db.mark_published(1)
    source_db.mark_published(2)
    assert source_db.claim_special_post_for_send("2026-12-10") is not None

    backup_file = tmp_path / "backup_test.db"
    source_db.create_backup(backup_file)
    assert backup_file.exists()

    # Validate clean backup
    stats = source_db.validate_sqlite_backup_file(backup_file)
    assert stats["cq_published"] == 2
    assert stats["cq_pending"] == 28
    assert stats["sp_sent"] == 1
    assert stats["sp_pending"] == 10

    # Reject non-SQLite file
    bad_txt = tmp_path / "not_a_db.db"
    bad_txt.write_text("plain text payload, definitely not sqlite", encoding="utf-8")
    with pytest.raises(ValueError, match="SQLite"):
        source_db.validate_sqlite_backup_file(bad_txt)

    # Reject SQLite DB missing required tables
    empty_sqlite = tmp_path / "wrong_schema.db"
    with closing(sqlite3.connect(str(empty_sqlite))) as conn:
        conn.execute("CREATE TABLE other_table (id INTEGER PRIMARY KEY);")
        conn.commit()
    with pytest.raises(ValueError, match="jadval"):
        source_db.validate_sqlite_backup_file(empty_sqlite)

    # Restore onto a fresh target DB
    target_db = ContentQueueDB(db_path=tmp_path / "target.db")
    target_db.mark_published(10)  # will be backed up before overwrite
    res = target_db.restore_from_backup(backup_file)

    assert res["safety_backup_path"] is not None
    assert Path(res["safety_backup_path"]).exists()
    restored_stats = target_db.get_backup_stats()
    assert restored_stats["cq_published"] == 2
    assert restored_stats["sp_sent"] == 1
    assert target_db.get_by_day(1)["status"] == "published"
    assert target_db.get_by_day(10)["status"] == "pending"
    assert target_db.get_special_post_by_date("2026-12-10")["is_sent"] == 1


@pytest.mark.asyncio
async def test_export_db_import_db_commands_and_stranger_protection(tmp_path: Path, monkeypatch):
    # Track temp directories created during /export_db to verify cleanup
    created_temp_dirs: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def tracking_mkdtemp(*args, **kwargs):
        p = Path(real_mkdtemp(*args, **kwargs))
        created_temp_dirs.append(p)
        return str(p)

    monkeypatch.setattr("assistant.handlers.tempfile.mkdtemp", tracking_mkdtemp)

    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path / "data",
        profile_path=tmp_path / "profile.md",
        channel_id="@Jumanazarov_Coder",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    # Seed live DB with state: 1 published daily post, 1 sent special post
    db = ContentQueueDB(db_path=settings.data_dir / "content_queue.db")
    db.mark_published(1)
    db.claim_special_post_for_send("2026-12-10")

    session = RecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator())

    dp = Dispatcher()
    dp.include_router(build_router(assistant, queue_db=db))

    owner_user = User(id=settings.owner_id, is_bot=False, first_name="Jaloliddin")
    owner_chat = Chat(id=settings.owner_id, type="private")
    stranger_user = User(id=999999999, is_bot=False, first_name="Stranger")
    stranger_chat = Chat(id=999999999, type="private")

    # 1. Stranger tries /export_db and /import_db -> MUST receive zero responses
    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=Message(
                message_id=1,
                date=datetime.now(),
                chat=stranger_chat,
                from_user=stranger_user,
                text="/export_db",
            ),
        ),
    )
    await dp.feed_update(
        bot,
        Update(
            update_id=2,
            message=Message(
                message_id=2,
                date=datetime.now(),
                chat=stranger_chat,
                from_user=stranger_user,
                text="/import_db",
            ),
        ),
    )
    assert len(session.requests) == 0

    # 2. Capture exported .db bytes while FSInputFile exists (before finally cleanup), then check cleanup
    captured_bytes: bytes | None = None
    real_make_request = session.make_request

    async def capture_send_document(b, method, timeout=None):
        nonlocal captured_bytes
        if isinstance(method, SendDocument):
            doc_path = Path(method.document.path)
            assert doc_path.exists()
            captured_bytes = doc_path.read_bytes()
        return await real_make_request(b, method, timeout=timeout)

    monkeypatch.setattr(session, "make_request", capture_send_document)

    await dp.feed_update(
        bot,
        Update(
            update_id=3,
            message=Message(
                message_id=3,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner_user,
                text="/export_db",
            ),
        ),
    )

    doc_reqs = [r for r in session.requests if isinstance(r, SendDocument)]
    assert len(doc_reqs) == 1
    export_req = doc_reqs[0]
    assert export_req.document.filename.startswith("backup_content_queue_")
    assert export_req.document.filename.endswith(".db")
    assert "content_queue" in export_req.caption
    assert "scheduled_special_posts" in export_req.caption
    assert "Bajarilgan: <b>1</b>" in export_req.caption
    assert "Yuborilgan: <b>1</b>" in export_req.caption
    assert captured_bytes is not None and captured_bytes.startswith(b"SQLite format 3\x00")
    # Verify temp directory was deleted after sending
    assert len(created_temp_dirs) == 1
    assert not created_temp_dirs[0].exists()

    # 3. Prepare an updated external backup file (days 1..3 published + 2026-12-12 sent)
    new_source = ContentQueueDB(db_path=tmp_path / "migrated.db")
    new_source.mark_published(1)
    new_source.mark_published(2)
    new_source.mark_published(3)
    new_source.claim_special_post_for_send("2026-12-10")
    new_source.claim_special_post_for_send("2026-12-12")
    upload_payload_path = tmp_path / "server_migration.db"
    new_source.create_backup(upload_payload_path)
    new_bytes = upload_payload_path.read_bytes()

    async def fake_download(file_obj, destination, **kwargs):
        dest_path = Path(destination)
        if getattr(file_obj, "file_id", "") == "valid_db_id":
            dest_path.write_bytes(new_bytes)
        else:
            dest_path.write_bytes(b"corrupted invalid bytes")
        return None

    monkeypatch.setattr(bot, "download", fake_download)

    # 4. Invalid file with /import_db -> rejected without overwriting existing live DB
    await dp.feed_update(
        bot,
        Update(
            update_id=4,
            message=Message(
                message_id=4,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner_user,
                document=Document(
                    file_id="bad_db_id",
                    file_unique_id="u_bad",
                    file_name="broken.db",
                    file_size=64,
                ),
                caption="/import_db",
            ),
        ),
    )
    msg_reqs = [r for r in session.requests if isinstance(r, SendMessage)]
    assert "tiklab bo‘lmadi" in msg_reqs[-1].text
    # Original live DB untouched (still 1 published)
    assert db.get_backup_stats()["cq_published"] == 1

    # 5. Valid .db file with /import_db caption -> safety backup created & DB restored
    await dp.feed_update(
        bot,
        Update(
            update_id=5,
            message=Message(
                message_id=5,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner_user,
                document=Document(
                    file_id="valid_db_id",
                    file_unique_id="u_good",
                    file_name="backup_content_queue_2026-12-12_22-30.db",
                    file_size=len(new_bytes),
                ),
                caption="/import_db",
            ),
        ),
    )
    msg_reqs2 = [r for r in session.requests if isinstance(r, SendMessage)]
    assert "Baza muvaffaqiyatli tiklandi!" in msg_reqs2[-1].text
    restored = db.get_backup_stats()
    assert restored["cq_published"] == 3
    assert restored["sp_sent"] == 2

    # 6. Reply style: user replies `/import_db` to an existing `.db` document message
    db.reset_queue()  # set back to 0 published so we verify reply import restores 3 again
    assert db.get_backup_stats()["cq_published"] == 0

    await dp.feed_update(
        bot,
        Update(
            update_id=6,
            message=Message(
                message_id=6,
                date=datetime.now(),
                chat=owner_chat,
                from_user=owner_user,
                text="/import_db",
                reply_to_message=Message(
                    message_id=99,
                    date=datetime.now(),
                    chat=owner_chat,
                    from_user=owner_user,
                    document=Document(
                        file_id="valid_db_id",
                        file_unique_id="u_good2",
                        file_name="reply_backup.db",
                        file_size=len(new_bytes),
                    ),
                ),
            ),
        ),
    )
    assert db.get_backup_stats()["cq_published"] == 3
    assert db.get_backup_stats()["sp_sent"] == 2
