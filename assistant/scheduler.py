"""Automated daily scheduler for Telegram channel posts.

Supports two independent Asia/Tashkent (+05) pipelines in APScheduler:
1. Daily 22:22 pipeline pulling from `content_queue` (30-day queue, direct publish).
2. Special December 2026 23:00 pipeline pulling from `scheduled_special_posts`
   (11 specific dates, duplicate-guarded via SQLite atomic claims, directly
   published to @Jumanazarov_Coder without approval prompts, followed by a short
   status notification to the owner).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from assistant.db import ContentQueueDB
from assistant.html_formatter import validate_and_format_html, validate_special_post_html

logger = logging.getLogger("scheduler")

TZ_TASHKENT = timezone(timedelta(hours=5))
TIMEZONE_NAME = "Asia/Tashkent"
DEFAULT_SPECIAL_CHANNEL = "@Jumanazarov_Coder"


def _build_channel_post_link(sent_msg: Any, chan: Any) -> Optional[str]:
    """Build a direct Telegram URL to a published channel message when metadata is available."""
    msg_id = getattr(sent_msg, "message_id", None)
    if type(msg_id) is not int or msg_id <= 0:
        return None

    chat_obj = getattr(sent_msg, "chat", None)
    username = getattr(chat_obj, "username", None)
    if isinstance(username, str) and username.strip():
        return f"https://t.me/{username.lstrip('@')}/{msg_id}"

    chan_str = str(chan).strip()
    if chan_str.startswith("@"):
        return f"https://t.me/{chan_str.lstrip('@')}/{msg_id}"
    if chan_str.startswith("-100") and chan_str[4:].isdigit():
        return f"https://t.me/c/{chan_str[4:]}/{msg_id}"
    return None


def build_special_hitl_keyboard(target_date: str) -> InlineKeyboardMarkup:
    """Inline keyboard for optional manual /preview_special inspection and publishing."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Kanalga chiqarish",
                    callback_data=f"special:pub:{target_date}",
                ),
                InlineKeyboardButton(
                    text="🔄 Qayta yozish",
                    callback_data=f"special:regen:{target_date}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ Bekor qilish",
                    callback_data=f"special:skip:{target_date}",
                ),
            ],
        ]
    )


class DailyChannelScheduler:
    """Manages both daily 22:22 and December 2026 23:00 automatic channel publishing pipelines."""

    def __init__(self, bot: Any, assistant: Any, owner_id: int, db: Optional[ContentQueueDB] = None):
        self.bot = bot
        self.assistant = assistant
        self.owner_id = owner_id
        self.db = db or ContentQueueDB()
        self.scheduler = AsyncIOScheduler(timezone=TIMEZONE_NAME)
        self._is_running = False

    def _resolve_special_channel(self) -> Any:
        chan = getattr(getattr(self.assistant, "channel_store", None), "channel_id", None)
        return chan or DEFAULT_SPECIAL_CHANNEL

    async def publish_next(self, dry_run: bool = False) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publishes or dry-runs the next pending post from the 22:22 daily queue."""
        post = self.db.get_next_pending()
        if not post:
            msg = "⚠️ Navbatda e'lon qilinmagan post qolmadi (barcha 30 ta post chiqarilgan)."
            logger.warning(msg)
            return False, msg, None

        day_number = post["day_number"]
        category = post["category"]
        topic = post["topic"]
        raw_content = post["content_html"]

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

        chan = self.assistant.channel_store.channel_id
        if not chan:
            err_msg = "⚠️ Kanal ulanmagan! Avval /setchannel orqali kanalni ulang."
            logger.error(err_msg)
            return False, err_msg, post

        try:
            await self.bot.send_message(
                chat_id=chan,
                text=final_html,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )

            self.db.mark_published(day_number)
            logger.info(f"✅ Post #{day_number} successfully published to channel {chan} at 22:22 Tashkent time.")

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

            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>22:22 postini #{day_number} chiqarishda xatolik yuz berdi:</b>\n<code>{err_text}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

            return False, f"Xatolik: {err_text}", post

    async def generate_special_draft(
        self,
        post: Dict[str, Any],
        *,
        use_ai: bool = True,
    ) -> Tuple[str, str]:
        """Generate and validate a December 2026 special post, falling back cleanly if AI fails."""
        post_type = post["post_type"]
        topic = post["topic"]
        target_date = post["target_date"]

        if use_ai and hasattr(self.assistant, "generate_special_channel_post"):
            try:
                raw_ai = await self.assistant.generate_special_channel_post(
                    topic=topic,
                    post_type=post_type,
                    target_date=target_date,
                )
                is_valid, formatted_ai, issues = validate_special_post_html(raw_ai, post_type=post_type)
                if is_valid:
                    return formatted_ai, "gemini"
                logger.warning(
                    f"AI draft for {target_date} failed validation ({issues}), using curated fallback."
                )
            except Exception as exc:
                logger.warning(
                    f"AI generation error for {target_date} ({exc}), using curated fallback."
                )

        _, fallback_html, _ = validate_special_post_html(post["fallback_html"], post_type=post_type)
        return fallback_html, "fallback"

    async def _publish_special_to_channel(
        self,
        target_date: str,
        candidate_html: str,
        source: str,
        *,
        notify_owner: bool = True,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Atomically publish a validated special post directly to the channel."""
        post = self.db.get_special_post_by_date(target_date)
        if not post:
            return False, f"❌ {target_date} sanasi uchun rejalashtirilgan post topilmadi.", None

        send_claimed = self.db.claim_special_post_for_send(target_date)
        if not send_claimed:
            return False, f"⚠️ {target_date} posti allaqachon kanalga chiqarilgan!", post

        is_valid, final_html, _ = validate_special_post_html(
            candidate_html,
            post_type=send_claimed["post_type"],
        )
        if not is_valid:
            _, final_html, _ = validate_special_post_html(
                send_claimed["fallback_html"],
                post_type=send_claimed["post_type"],
            )

        chan = self._resolve_special_channel()
        try:
            sent_msg = await self.bot.send_message(
                chat_id=chan,
                text=final_html,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            post_link = _build_channel_post_link(sent_msg, chan)
            logger.info(
                f"🚀 Special post for {target_date} published automatically to channel {chan} ({source})!"
            )

            if notify_owner:
                type_label = (
                    "Kodli post (Python)" if send_claimed["post_type"] == "code" else "Muhandislik maqolasi"
                )
                link_line = (
                    f'🔗 <b>Havola:</b> <a href="{post_link}">Kanaldagi postni ochish</a>'
                    if post_link
                    else f"📢 <b>Kanal:</b> <code>{chan}</code>"
                )
                notify_text = (
                    f"🚀 <b>23:00 Maxsus post kanalga avtomatik joylandi!</b>\n"
                    f"📅 <b>Sana:</b> <code>{target_date}</code> | 🏷 <b>Tur:</b> <i>{type_label}</i>\n"
                    f"📌 <b>Mavzu:</b> <i>{send_claimed['topic']}</i>\n"
                    f"📊 <b>Holat:</b> <code>sent</code> (<code>is_sent=1</code>) | ⚙️ <b>Manba:</b> <code>{source}</code>\n"
                    f"{link_line}"
                )
                try:
                    await self.bot.send_message(
                        chat_id=self.owner_id,
                        text=notify_text,
                        parse_mode="HTML",
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                    )
                except Exception as exc_notify:
                    logger.warning(f"Failed to notify owner after special post publish: {exc_notify}")

            return True, f"✅ {target_date} posti kanalga muvaffaqiyatli chiqarildi!", {
                "target_date": target_date,
                "post_type": send_claimed["post_type"],
                "topic": send_claimed["topic"],
                "html": final_html,
                "source": source,
                "post_link": post_link,
                "channel": chan,
            }
        except Exception as exc:
            err_text = str(exc)
            logger.error(f"❌ Failed to publish special post {target_date}: {err_text}")
            self.db.rollback_special_send_claim(target_date, err_text)
            if notify_owner:
                try:
                    await self.bot.send_message(
                        chat_id=self.owner_id,
                        text=(
                            f"❌ <b>23:00 ({target_date}) postini kanalga joylashda xatolik:</b>\n"
                            f"<code>{err_text}</code>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            return False, f"Kanalga yuborishda xatolik: {err_text}", send_claimed

    async def trigger_special_post(
        self,
        target_date: Optional[str] = None,
        *,
        dry_run: bool = False,
        use_ai: bool = True,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Generate and immediately publish a scheduled December 2026 post at 23:00 without approval prompts."""
        today_str = target_date or datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        post = self.db.get_special_post_by_date(today_str)
        if not post:
            return False, f"Bugun ({today_str}) uchun 23:00 maxsus posti rejalashtirilmagan.", None

        if dry_run:
            candidate = post.get("draft_html") or post["fallback_html"]
            is_valid, final_html, issues = validate_special_post_html(
                candidate,
                post_type=post["post_type"],
            )
            msg = (
                f"[DRY-RUN] {today_str} ({post['post_type']}) tayyor"
                if is_valid
                else f"[DRY-RUN] {today_str} xatoliklar: {', '.join(issues)}"
            )
            return is_valid, msg, {
                "target_date": today_str,
                "post_type": post["post_type"],
                "topic": post["topic"],
                "status": post["status"],
                "html": final_html,
                "issues": issues,
            }

        # Atomic duplicate guard: only 1 worker/trigger per date can ever claim generation
        claimed = self.db.claim_special_post_for_generation(today_str)
        if not claimed:
            msg = (
                f"⏭ Dublikat bloklandi: {today_str} uchun post allaqachon generatsiya qilingan "
                f"yoki kanalga yuborilgan (holat: {post.get('status')})."
            )
            logger.info(msg)
            return False, msg, post

        final_html, source = await self.generate_special_draft(claimed, use_ai=use_ai)
        self.db.save_special_post_draft(today_str, final_html)

        return await self._publish_special_to_channel(
            today_str,
            final_html,
            source,
            notify_owner=True,
        )

    async def approve_and_publish_special_post(
        self,
        target_date: str,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publish an existing/manual special post draft to the channel (manual /preview_special action)."""
        post = self.db.get_special_post_by_date(target_date)
        if not post:
            return False, f"❌ {target_date} sanasi uchun rejalashtirilgan post topilmadi.", None

        candidate = post.get("draft_html") or post["fallback_html"]
        return await self._publish_special_to_channel(
            target_date,
            candidate,
            source="manual",
            notify_owner=False,
        )

    async def _daily_job(self) -> None:
        """Triggered daily at 22:22 Asia/Tashkent by APScheduler."""
        logger.info("⏰ 22:22 Asia/Tashkent job triggered! Publishing next queue post...")
        await self.publish_next(dry_run=False)

    async def _special_december_job(self) -> None:
        """Triggered daily at 23:00 Asia/Tashkent; generates and directly publishes on the 11 Dec 2026 dates."""
        today_str = datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        logger.info(f"⏰ 23:00 Asia/Tashkent check running for {today_str}...")
        await self.trigger_special_post(target_date=today_str, dry_run=False)

    def start(self) -> None:
        """Start APScheduler with daily 22:22 and December 23:00 Tashkent cron triggers."""
        if self._is_running:
            return

        # 1. Existing daily 22:22 queue publisher
        self.scheduler.add_job(
            self._daily_job,
            trigger=CronTrigger(hour=22, minute=22, second=0, timezone=TIMEZONE_NAME),
            id="daily_channel_post_2222",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 2. December 2026 23:00 autonomous publisher (runs only on matching scheduled_special_posts dates)
        self.scheduler.add_job(
            self._special_december_job,
            trigger=CronTrigger(hour=23, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="december_special_post_2300",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        self.scheduler.start()
        self._is_running = True
        logger.info(
            "📅 DailyChannelScheduler started: 22:22 daily queue + 23:00 Dec 2026 auto-publish schedule (Asia/Tashkent)."
        )

    def shutdown(self) -> None:
        """Stop scheduler."""
        if self._is_running:
            self.scheduler.shutdown(wait=False)
            self._is_running = False
            logger.info("DailyChannelScheduler stopped.")
