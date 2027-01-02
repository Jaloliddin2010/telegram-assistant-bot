from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramUnauthorizedError

from assistant.config import (
    SETTING_KEYS,
    ConfigError,
    Settings,
    env_file_warning,
    load_settings,
)
from assistant.db import ContentQueueDB
from assistant.gemini_client import (
    GeminiClient,
    GeminiError,
    make_gemini_client,
)
from assistant.handlers import (
    ALLOWED_UPDATES,
    build_router,
)
from assistant.language import detect_language
from assistant.service import enforce_new_uzbek_post_processing
from assistant.prompts import build_system_prompt, build_user_prompt
from assistant.scheduler import DailyChannelScheduler
from assistant.service import build_assistant, read_profile
from assistant.store import ensure_private_dir
from challenge_schedule import ChallengeChannelScheduler, ChallengeStateStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("bot")


def settings_from_process_env(require_telegram: bool = True) -> Settings:
    """Read configuration from os.environ and clean sensitive keys in finally."""
    source: dict[str, Any] = {}
    for key in SETTING_KEYS:
        if key in os.environ:
            source[key] = os.environ[key]

    try:
        return load_settings(source=source, require_telegram=require_telegram)
    finally:
        # Erase sensitive keys from process environment so child processes don't inherit them
        for key in SETTING_KEYS:
            os.environ.pop(key, None)


async def check_gemini(settings: Settings) -> int:
    """Run inspect check on Gemini connectivity."""
    print("Checking Gemini API connection...")
    client = make_gemini_client(settings)
    try:
        res = await client.inspect()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        if res.get("status") == "healthy":
            print(f"✅ Gemini is healthy and responsive ({res.get('auth')}).")
            return 0
        else:
            print("⚠️ Unexpected response from Gemini.")
            return 1
    except GeminiError as e:
        print(f"❌ Gemini check failed: {e.message}")
        if e.detail:
            print(f"Detail: {e.detail}")
        return 1
    except Exception as e:
        print(f"❌ Unexpected error during Gemini check: {e}")
        return 1


async def try_message(settings: Settings, message_text: str) -> int:
    """Simulate a reply to an incoming message without connecting to Telegram."""
    client = make_gemini_client(settings)
    lang = detect_language(message_text)
    profile = read_profile(settings.profile_path)
    now_str = "2026-11-20 12:00:00"

    system_prompt = build_system_prompt(profile, now_str)
    fake_history = [{"role": "other", "name": "User", "text": message_text, "lang": lang, "ts": 0.0}]
    user_prompt = build_user_prompt(fake_history, lang)

    print(f"\n--- Simulated Incoming Message ---")
    print(f"Input: {message_text}")
    print(f"Detected Language: {lang or 'unknown'}")
    print(f"Generating reply with model {settings.gemini_model}...")

    try:
        reply = enforce_new_uzbek_post_processing(
            await client.generate(system_prompt, user_prompt),
            preserve_fenced_markdown=True,
        )
        print(f"\n--- Generated Reply ---")
        print(reply)
        print("-----------------------")
        return 0
    except GeminiError as e:
        print(f"❌ Error generating reply: {e.message}")
        return 1


def parse_healthcheck_port(raw_port: str | None = None) -> int | None:
    """Parse optional PORT environment variable for cloud HTTP healthchecks (e.g. Render)."""
    value = os.environ.get("PORT", "") if raw_port is None else raw_port
    cleaned = str(value).strip()
    if not cleaned:
        return None
    try:
        port = int(cleaned)
    except ValueError:
        logger.warning(f"Ignoring invalid PORT value: {cleaned!r}")
        return None
    if not (1 <= port <= 65535):
        logger.warning(f"Ignoring out-of-range PORT value: {port}")
        return None
    return port


async def start_healthcheck_server(port: int, host: str = "0.0.0.0") -> web.AppRunner:
    """Start lightweight aiohttp HTTP healthcheck server answering GET / and GET /healthz with 200 ok."""
    async def _ok(_request: web.Request) -> web.Response:
        return web.Response(text="ok", status=200, content_type="text/plain")

    app = web.Application()
    app.router.add_get("/", _ok)
    app.router.add_get("/healthz", _ok)

    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    logger.info(f"HTTP healthcheck server listening on http://{host}:{port} (/ and /healthz)")
    return runner


async def run_bot(settings: Settings) -> int:
    """Run Telegram bot polling (plus optional HTTP healthcheck when PORT is set)."""
    data_dir = ensure_private_dir(settings.data_dir)

    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()

    db_path = settings.resolved_db_path
    ensure_private_dir(db_path.parent)
    queue_db = ContentQueueDB(db_path)
    assistant = build_assistant(settings, db=queue_db)
    scheduler = DailyChannelScheduler(bot, assistant, settings.owner_id, db=queue_db)
    scheduler.start()

    challenge_scheduler = ChallengeChannelScheduler(
        bot=bot,
        channel_id=assistant.channel_store.channel_id or "@Jumanazarov_Coder",
        channel_resolver=lambda: assistant.channel_store.channel_id or "@Jumanazarov_Coder",
        llm_generate=assistant.generator.generate,
        state_store=ChallengeStateStore(settings.data_dir / "challenge_state.json"),
    )
    challenge_scheduler.start()

    router = build_router(
        assistant,
        scheduler=scheduler,
        queue_db=queue_db,
        challenge_scheduler=challenge_scheduler,
    )
    dp.include_router(router)

    health_runner: web.AppRunner | None = None
    try:
        health_port = parse_healthcheck_port()
        if health_port is not None:
            health_runner = await start_healthcheck_server(health_port)

        try:
            me = await bot.get_me()
        except TelegramUnauthorizedError:
            print("❌ Telegram authorization failed: invalid TELEGRAM_BOT_TOKEN.", file=sys.stderr)
            return 2
        except Exception as e:
            print(f"❌ Failed to connect to Telegram: {e}", file=sys.stderr)
            return 2

        mode_label = "AUTO-SEND ⚠️ (Replies will be sent to real users!)" if settings.auto_send else "PREVIEW (Replies will only be logged)"
        logger.info(f"Bot @{me.username} is running!")
        logger.info(f"Mode: {mode_label}")
        logger.info(f"Gemini Auth: {settings.gemini_auth_mode}")
        logger.info(f"Gemini Model: {settings.gemini_model}")
        logger.info(f"SQLite DB: {db_path}")

        if assistant.state.paused:
            logger.warning("Bot is starting in PAUSED state. Send /resume to unpause.")

        profile_text = read_profile(settings.profile_path)
        if not profile_text or "Ism:" in profile_text and not any(line.startswith("- Ism:") and len(line) > 7 for line in profile_text.splitlines()):
            logger.warning(
                f"profile.md ({settings.profile_path}) appears to be empty or uncustomized. "
                f"Please update it with your personal information."
            )

        try:
            await scheduler.catch_up_missed_posts()
        except Exception as e_catchup:
            logger.warning(f"Startup catch-up check failed (continuing normally): {e_catchup}")

        await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)
    finally:
        assistant.cancel_all_debounces()
        if health_runner is not None:
            await health_runner.cleanup()
        challenge_scheduler.shutdown()
        scheduler.shutdown()
        await bot.session.close()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Telegram Business Personal Assistant Bot")
    parser.add_argument(
        "--settings-from-env",
        action="store_true",
        help="Load settings from environment variables (container/Railway mode)",
    )
    parser.add_argument(
        "--check-gemini",
        action="store_true",
        help="Check Gemini API connectivity without running the bot",
    )
    parser.add_argument(
        "--try",
        dest="try_text",
        type=str,
        help="Test generating a response for a sample text without running the bot",
    )

    args = parser.parse_args()

    # Determine whether Telegram settings are strictly required
    is_check_or_try = args.check_gemini or (args.try_text is not None)
    require_telegram = not is_check_or_try

    try:
        if args.settings_from_env:
            settings = settings_from_process_env(require_telegram=require_telegram)
        else:
            # Local mode: check .env permissions
            env_path = Path(".env")
            warning = env_file_warning(env_path)
            if warning:
                logger.warning(warning)
            settings = load_settings(env_file=env_path, require_telegram=require_telegram)
    except ConfigError as e:
        print(f"❌ Configuration error: {e}", file=sys.stderr)
        return 2

    if args.check_gemini:
        return asyncio.run(check_gemini(settings))

    if args.try_text is not None:
        return asyncio.run(try_message(settings, args.try_text))

    return asyncio.run(run_bot(settings))


if __name__ == "__main__":
    sys.exit(main())
