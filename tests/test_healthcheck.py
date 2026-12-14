"""Tests for optional HTTP healthcheck server in bot.py (Render Web Service compatibility)."""

from __future__ import annotations

import socket
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

import bot as bot_module
from assistant.config import Settings


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_parse_healthcheck_port(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PORT", raising=False)
    assert bot_module.parse_healthcheck_port() is None

    monkeypatch.setenv("PORT", "")
    assert bot_module.parse_healthcheck_port() is None

    monkeypatch.setenv("PORT", "10000")
    assert bot_module.parse_healthcheck_port() == 10000

    assert bot_module.parse_healthcheck_port("not-a-port") is None
    assert bot_module.parse_healthcheck_port("0") is None
    assert bot_module.parse_healthcheck_port("70000") is None


@pytest.mark.asyncio
async def test_healthcheck_server_responds_ok_and_404():
    port = _get_free_port()
    runner = await bot_module.start_healthcheck_server(port=port, host="127.0.0.1")
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{port}/") as resp_root:
                assert resp_root.status == 200
                assert await resp_root.text() == "ok"

            async with session.get(f"http://127.0.0.1:{port}/healthz") as resp_health:
                assert resp_health.status == 200
                assert await resp_health.text() == "ok"

            async with session.get(f"http://127.0.0.1:{port}/unknown") as resp_404:
                assert resp_404.status == 404
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_run_bot_only_starts_healthcheck_when_port_is_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    settings = Settings(
        owner_id=42,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path / "data",
        profile_path=tmp_path / "profile.md",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    fake_bot = MagicMock()
    fake_me = MagicMock()
    fake_me.username = "test_bot"
    fake_bot.get_me = AsyncMock(return_value=fake_me)
    fake_bot.session.close = AsyncMock()

    fake_dp = MagicMock()
    fake_dp.include_router = MagicMock()
    fake_dp.start_polling = AsyncMock()

    fake_sched = MagicMock()
    fake_runner = MagicMock()
    fake_runner.cleanup = AsyncMock()

    # 1. Without PORT -> healthcheck server must NOT start
    monkeypatch.delenv("PORT", raising=False)
    with (
        patch.object(bot_module, "Bot", return_value=fake_bot),
        patch.object(bot_module, "Dispatcher", return_value=fake_dp),
        patch.object(bot_module, "DailyChannelScheduler", return_value=fake_sched),
        patch.object(bot_module, "start_healthcheck_server", new=AsyncMock(return_value=fake_runner)) as mock_start,
    ):
        rc = await bot_module.run_bot(settings)
        assert rc == 0
        mock_start.assert_not_awaited()
        fake_sched.shutdown.assert_called_once()
        fake_bot.session.close.assert_awaited_once()

    # 2. With PORT=10000 -> healthcheck server starts and cleans up cleanly
    fake_sched.reset_mock()
    fake_bot.session.close.reset_mock()
    fake_runner.cleanup.reset_mock()
    monkeypatch.setenv("PORT", "10000")
    with (
        patch.object(bot_module, "Bot", return_value=fake_bot),
        patch.object(bot_module, "Dispatcher", return_value=fake_dp),
        patch.object(bot_module, "DailyChannelScheduler", return_value=fake_sched),
        patch.object(bot_module, "start_healthcheck_server", new=AsyncMock(return_value=fake_runner)) as mock_start,
    ):
        rc = await bot_module.run_bot(settings)
        assert rc == 0
        mock_start.assert_awaited_once_with(10000)
        fake_runner.cleanup.assert_awaited_once()
        fake_sched.shutdown.assert_called_once()
        fake_bot.session.close.assert_awaited_once()
