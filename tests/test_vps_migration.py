"""Tests for VPS migration readiness: DB_PATH config, full 5-table backup/restore, and deploy/ files."""

from __future__ import annotations

import configparser
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendDocument
from aiogram.types import Chat, Message, Update, User

from assistant.config import SETTING_KEYS, Settings, load_settings
from assistant.db import ContentQueueDB
from assistant.handlers import build_router
from assistant.html_formatter import check_new_uzbek_alphabet_issues
from assistant.service import Assistant
from bot import settings_from_process_env
from tests.conftest import FakeGenerator, RecordingSession


def test_db_path_setting_from_env_and_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert "DB_PATH" in SETTING_KEYS

    default_settings = Settings(owner_id=1, bot_token="123:abc", data_dir=tmp_path / "data")
    assert default_settings.resolved_db_path == tmp_path / "data" / "content_queue.db"

    custom_db = tmp_path / "custom_dir" / "prod_bot.db"
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"TELEGRAM_BOT_TOKEN=123:abc\nOWNER_ID=42\nDB_PATH={custom_db}\n",
        encoding="utf-8",
    )
    loaded = load_settings(env_file)
    assert loaded.db_path == custom_db
    assert loaded.resolved_db_path == custom_db

    # Process environment (--settings-from-env used by systemd)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:envtok")
    monkeypatch.setenv("OWNER_ID", "99")
    monkeypatch.setenv("DB_PATH", str(custom_db))
    env_settings = settings_from_process_env(require_telegram=True)
    assert env_settings.resolved_db_path == custom_db


def test_full_five_table_backup_and_restore_preserves_progress(tmp_path: Path):
    src_path = tmp_path / "railway_src.db"
    src = ContentQueueDB(db_path=src_path)

    # Simulate progress: #01-#18 published (next is #19), 2 Dec special posts sent
    with sqlite3.connect(src_path) as conn:
        conn.execute("UPDATE content_queue SET status = 'published' WHERE day_number <= 18")
        conn.execute(
            "UPDATE scheduled_special_posts SET is_sent = 1, is_generated = 1, status = 'sent' "
            "WHERE target_date IN ('2026-12-10', '2026-12-12')"
        )
        conn.commit()

    # Seed digests #01 & #02
    src.record_weekly_digest(
        digest_number=1,
        title="🔥 AI Dayjest #01: LLM",
        content_html="<b>#01</b>",
        sources_ok=10,
        sources_total=14,
        source_mode="fallback",
        status="published",
    )
    src.record_weekly_digest(
        digest_number=2,
        title="🔥 AI Dayjest #02: RAG",
        content_html="<b>#02</b>",
        sources_ok=12,
        sources_total=14,
        source_mode="gemini",
        status="published",
    )

    # Seed quiz + regular poll with live votes
    assert src.record_sent_poll(
        poll_key="quiz_1",
        poll_type="quiz",
        question="Python savoli?",
        options=["A", "B", "C", "D"],
        correct_option_id=1,
        explanation="Izoh",
        telegram_poll_id="tg_q1",
        message_id=101,
        channel_id="@Jumanazarov_Coder",
    )
    assert src.record_sent_poll(
        poll_key="poll_1",
        poll_type="regular",
        question="Keyingi mavzu?",
        options=["RAG", "Agent", "MCP", "Deploy"],
        telegram_poll_id="tg_p1",
        message_id=102,
        channel_id="@Jumanazarov_Coder",
    )
    assert src.update_poll_votes(
        telegram_poll_id="tg_p1",
        option_votes=[3, 9, 2, 1],
        total_voters=15,
    )

    # Seed sent GitHub repo spotlight
    assert src.record_sent_repo(
        repo_full_name="pydantic/pydantic",
        url="https://github.com/pydantic/pydantic",
        install_cmd="pip install pydantic",
        stars=25000,
        source_mode="github_api",
        message_id=205,
        channel_id="@Jumanazarov_Coder",
    )

    backup_file = tmp_path / "exported_full.db"
    src.create_backup(backup_file)

    target_db = ContentQueueDB(db_path=tmp_path / "vps_target.db")
    stats = target_db.validate_sqlite_backup_file(backup_file)
    assert stats["cq_published"] == 18
    assert stats["sp_sent"] == 2
    assert stats["wd_published"] == 2
    assert stats["cp_quiz"] == 1
    assert stats["cp_regular"] == 1
    assert stats["rs_total"] == 1

    res = target_db.restore_from_backup(backup_file)
    assert res["stats"]["cq_published"] == 18
    assert target_db.get_next_pending()["day_number"] == 19
    assert target_db.get_special_post_by_date("2026-12-10")["is_sent"] == 1
    assert target_db.get_special_post_by_date("2026-12-12")["is_sent"] == 1
    assert target_db.get_next_digest_number() == 3

    poll_summary = target_db.get_poll_results_summary()
    assert poll_summary is not None
    assert poll_summary["total_voters"] == 15
    assert poll_summary["winners"][0]["text"] == "Agent"
    assert poll_summary["winners"][0]["votes"] == 9
    assert target_db.is_repo_sent("pydantic/pydantic") is True


def test_validate_rejects_corrupted_optional_table_schema(tmp_path: Path):
    bad_db = tmp_path / "bad_optional.db"
    ContentQueueDB(db_path=bad_db)
    with sqlite3.connect(bad_db) as conn:
        conn.execute("DROP TABLE repo_spotlights")
        conn.execute("CREATE TABLE repo_spotlights (id INTEGER PRIMARY KEY, wrong_col TEXT)")
        conn.commit()

    checker = ContentQueueDB(db_path=tmp_path / "checker.db")
    with pytest.raises(ValueError, match="repo_spotlights"):
        checker.validate_sqlite_backup_file(bad_db)


@pytest.mark.asyncio
async def test_export_db_caption_includes_all_five_tables(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")
    db = ContentQueueDB(db_path=settings.resolved_db_path)
    db.record_weekly_digest(
        digest_number=1,
        title="🔥 AI Dayjest #01",
        content_html="<b>Test</b>",
        sources_ok=10,
        sources_total=14,
    )
    db.record_sent_repo(
        repo_full_name="encode/httpx",
        url="https://github.com/encode/httpx",
        install_cmd="pip install httpx",
    )

    session = RecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    assistant = Assistant(settings, FakeGenerator())
    dp = Dispatcher()
    dp.include_router(build_router(assistant, queue_db=db))

    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=Message(
                message_id=10,
                date=datetime.now(),
                chat=Chat(id=settings.owner_id, type="private"),
                from_user=User(id=settings.owner_id, is_bot=False, first_name="Owner"),
                text="/export_db",
            ),
        ),
    )
    docs = [r for r in session.requests if isinstance(r, SendDocument)]
    assert len(docs) == 1
    cap = docs[0].caption or ""
    assert "content_queue" in cap
    assert "scheduled_special_posts" in cap
    assert "weekly_digests" in cap
    assert "channel_polls" in cap
    assert "repo_spotlights" in cap


def test_deploy_files_exist_and_follow_security_and_alphabet_rules():
    repo_root = Path(__file__).resolve().parent.parent
    setup_sh = repo_root / "deploy" / "vps_setup.sh"
    service_file = repo_root / "deploy" / "telegram-assistant-bot.service"
    migration_md = repo_root / "deploy" / "README_MIGRATION.md"

    assert setup_sh.exists()
    assert service_file.exists()
    assert migration_md.exists()

    sh_text = setup_sh.read_text(encoding="utf-8")
    assert "set -euo pipefail" in sh_text
    assert "Asia/Tashkent" in sh_text
    assert "python3.13" in sh_text
    assert "requirements.txt" in sh_text
    assert "chmod 600" in sh_text
    assert "systemctl daemon-reload" in sh_text
    assert "TELEGRAM_BOT_TOKEN=" not in sh_text

    cfg = configparser.ConfigParser(strict=False)
    cfg.read(service_file, encoding="utf-8")
    svc = cfg["Service"]
    assert svc["Restart"] == "always"
    assert svc["RestartSec"] == "5"
    assert svc["EnvironmentFile"] == "/opt/telegram-assistant-bot/.env"
    assert "TZ=Asia/Tashkent" in service_file.read_text(encoding="utf-8")
    assert "--settings-from-env" in svc["ExecStart"]

    md_text = migration_md.read_text(encoding="utf-8")
    for expected in (
        "/export_db",
        "/import_db",
        "DB_PATH",
        "Railway",
        "Pause / Stop",
        "systemctl enable --now telegram-assistant-bot.service",
        "#19",
    ):
        assert expected in md_text

    # Mask fenced code blocks, inline code, URLs, and capitalized product names before Uzbek alphabet check
    prose = re.sub(r"```.*?```", "", md_text, flags=re.DOTALL)
    prose = re.sub(r"`[^`\n]+`", "", prose)
    prose = re.sub(r"https?://\S+", "", prose)
    assert check_new_uzbek_alphabet_issues(prose) == []
