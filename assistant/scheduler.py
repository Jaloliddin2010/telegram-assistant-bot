"""Automated daily scheduler for Telegram channel posts at 22:22 Asia/Tashkent.

Uses APScheduler with an asyncio worker loop, pulls from SQLite content queue,
validates HTML, disables link previews, and notifies the owner upon publishing.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from aiogram.types import LinkPreviewOptions
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from assistant.db import ContentQueueDB
from assistant.html_formatter import validate_and_format_html

logger = logging.getLogger("scheduler")

TZ_TASHKENT = timezone(timedelta(hours=5))
TIMEZONE_NAME = "Asia/Tashkent"


class DailyChannelScheduler:
    """Manages the daily 22:22 Tashkent automated post publishing pipeline."""

    def __init__(self, bot: Any, assistant: Any, owner_id: int, db: Optional[ContentQueueDB] = None):
        self.bot = bot
        self.assistant = assistant
        self.owner_id = owner_id
        self.db = db or ContentQueueDB()
        self.scheduler = AsyncIOScheduler(timezone=TIMEZONE_NAME)
        self._is_running = False

    async def publish_next(self, dry_run: bool = False) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publishes or dry-runs the next pending post from the queue.

        Returns:
            (success: bool, message: str, post_data: Optional[Dict])
        """
        post = self.db.get_next_pending()
        if not post:
            msg = "⚠️ Navbatda e'lon qilinmagan post qolmadi (barcha 30 ta post chiqarilgan)."
            logger.warning(msg)
            return False, msg, None

        day_number = post["day_number"]
        category = post["category"]
        topic = post["topic"]
        raw_content = post["content_html"]

        # Validate and format HTML
        is_valid, final_html, issues = validate_and_format_html(raw_content)
        if not is_valid:
            err_msg = f"HTML formatlash xatoliklari: {', '.join(issues)}"
            logger.error(f"Post #{day_number} invalid HTML: {err_msg}")
            if not dry_run:
                self.db.mark_failed(day_number, err_msg)
            return False, err_msg, post

        if dry_run:
            logger.info(f"[DRY-RUN] Post #{day_number} is valid and ready to publish.")
            return True, f"[DRY-RUN] Post #{day_number} tayyor", {
                "day_number": day_number,
                "category": category,
                "topic": topic,
                "html": final_html,
            }

        # Check channel
        chan = self.assistant.channel_store.channel_id
        if not chan:
            err_msg = "⚠️ Kanal ulanmagan! Avval /setchannel orqali kanalni ulang."
            logger.error(err_msg)
            return False, err_msg, post

        try:
            # Send message to channel with LinkPreviewOptions(is_disabled=True)
            await self.bot.send_message(
                chat_id=chan,
                text=final_html,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )

            # Mark published in SQLite
            self.db.mark_published(day_number)
            logger.info(f"✅ Post #{day_number} successfully published to channel {chan} at 22:22 Tashkent time.")

            # Notify owner
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"🚀 <b>Post #{day_number} kanalga muvaffaqiyatli chiqarildi! (22:22)</b>\n"
                        f"📌 <i>{topic}</i>\n\n{final_html}"
                    ),
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as e_notify:
                logger.warning(f"Failed to notify owner about published post: {e_notify}")

            return True, f"✅ Post #{day_number} kanalga muvaffaqiyatli chiqarildi!", post

        except Exception as e_pub:
            err_text = str(e_pub)
            logger.error(f"❌ Failed to publish post #{day_number} to channel: {err_text}")
            self.db.mark_failed(day_number, err_text)

            # Alert owner about error
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>22:22 postini #{day_number} chiqarishda xatolik yuz berdi:</b>\n<code>{err_text}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

            return False, f"Xatolik: {err_text}", post

    async def _daily_job(self) -> None:
        """Triggered daily at 22:22 Asia/Tashkent by APScheduler."""
        logger.info("⏰ 22:22 Asia/Tashkent job triggered! Publishing next post...")
        await self.publish_next(dry_run=False)

    def start(self) -> None:
        """Start APScheduler with daily 22:22 Tashkent cron trigger."""
        if self._is_running:
            return

        # Trigger every day at 22:22:00 Asia/Tashkent
        trigger = CronTrigger(hour=22, minute=22, second=0, timezone=TIMEZONE_NAME)
        self.scheduler.add_job(
            self._daily_job,
            trigger=trigger,
            id="daily_channel_post_2222",
            replace_existing=True,
            misfire_grace_time=3600,  # Grace time: 1 hour if server restarted right around 22:22
        )
        self.scheduler.start()
        self._is_running = True
        logger.info("📅 DailyChannelScheduler started: scheduled every day at 22:22 Asia/Tashkent.")

    def shutdown(self) -> None:
        """Stop scheduler."""
        if self._is_running:
            self.scheduler.shutdown(wait=False)
            self._is_running = False
            logger.info("DailyChannelScheduler stopped.")
