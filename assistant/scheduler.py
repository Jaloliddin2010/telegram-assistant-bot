"""Automated Telegram channel scheduler (`Asia/Tashkent` / UTC+5).

Supports seven independent APScheduler jobs sharing the unified @Jumanazarov_Coder
brand style, New Uzbek Latin alphabet enforcement, practical code blocks, and >= 5 emojis:
1. Daily 20:00 pipeline pulling from `content_queue` (30-day queue, resumes from next pending day).
2. Special December 2026 23:00 pipeline pulling from `scheduled_special_posts` (11 specific dates).
3. Weekly Sunday 21:00 AI Engineering Digest (`weekly_ai_news_digest`, 7 categories / 14 sources, <=4096 chars).
4. Weekly Wednesday 19:00 Python/AI Engineering Quiz (`weekly_quiz_wednesday_1900`, `type="quiz"`).
5. Weekly Saturday 19:00 Community Survey (`weekly_poll_saturday_1900`, `type="regular"`).
6. Weekly Friday 19:00 '1 daqiqalik GitHub topilmasi' (`weekly_github_repo_spotlight`).
7. Auto DB Backup (`auto_db_backup_2330`, Mon/Wed/Fri/Sun at 23:30 Asia/Tashkent).
"""

from __future__ import annotations

import asyncio
import html
import inspect
import logging
import os
import re
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from assistant.alerts import AdminAlertManager, classify_gemini_alert_type
from assistant.db import ContentQueueDB
from assistant.html_formatter import (
    DIGEST_HARD_MAX_CHARS,
    DIGEST_RECOMMENDED_MAX_CHARS,
    TELEGRAM_MESSAGE_LIMIT,
    enforce_telegram_length_limit,
    to_new_uzbek_alphabet,
    validate_and_format_html,
    validate_unified_brand_post,
    validate_weekly_digest_html,
)
from assistant.media_sender import send_news_media_post
from assistant.news_fetcher import (
    UrlFetcher,
    WeeklyDigestReport,
    build_digest_fallback_html,
    fetch_media_news_items,
    fetch_weekly_ai_news,
    prepare_real_news_post_html,
    select_top_news_items,
)
from assistant.polls import (
    PollItem,
    format_poll_results_html,
    pick_next_unsent_poll,
    send_poll_to_channel,
)
from assistant.repo_spotlight import (
    RepoSpotlight,
    RepoUrlFetcher,
    format_repo_spotlight_html,
    select_next_repo_spotlight,
)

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
                    text="✅ Kanalga çiqariş",
                    callback_data=f"special:pub:{target_date}",
                ),
                InlineKeyboardButton(
                    text="🔄 Qayta yoziş",
                    callback_data=f"special:regen:{target_date}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="❌ Bekor qiliş",
                    callback_data=f"special:skip:{target_date}",
                ),
            ],
        ]
    )


def build_portfolio_idea_fallback_html(idea: Dict[str, Any]) -> str:
    """Deterministic New Uzbek Latin HTML fallback for an AI Portfolio idea post."""
    num = int(idea["num"])
    title = html.escape(to_new_uzbek_alphabet(str(idea["title"]).strip()))
    goal = html.escape(to_new_uzbek_alphabet(str(idea["goal"]).strip()))
    tech = html.escape(str(idea["tech_stack"]).strip())
    return (
        f"💡 <b>AI Portfolio — #{num}/20: {title}</b>\n\n"
        f"🧠 <i>Bu hali qilinmagan ğoya / kontsept (Build in Public).</i> "
        f"Real biznes muammosini yeçiş uçun rejalaştirilgan amaliy loyiha kontsepti.\n\n"
        f"🎯 <b>Maqsad:</b> {goal}\n"
        f"🛠 <b>Texnologiyalar:</b> <code>{tech}</code>\n\n"
        f"Şulardan qaysi birini birinçi yasab köray? Izohda raqamini yozing 👇\n"
        f"🚀 Agar biznesingizga şunday yeçim kerak bölsa — yozing!\n\n"
        f"#ai_engineering #python #build_in_public #ai_portfolio\n\n"
        f'📩 Aloqa: @ltzz_999 | 💻 GitHub: <a href="https://github.com/jumanazarov-coder">github.com/jumanazarov-coder</a>'
    )


class DailyChannelScheduler:
    """Manages daily 20:00, Dec 23:00, Sun 21:00 digest, Fri 19:00 repo spotlight, and Wed/Sat 19:00 polls."""

    def __init__(
        self,
        bot: Any,
        assistant: Any,
        owner_id: int,
        db: Optional[ContentQueueDB] = None,
        *,
        news_fetcher: Optional[Callable[[], Awaitable[WeeklyDigestReport]]] = None,
        repo_fetcher: Optional[RepoUrlFetcher] = None,
        alerts: Optional[AdminAlertManager] = None,
    ):
        self.bot = bot
        self.assistant = assistant
        self.owner_id = owner_id
        self.db = db or ContentQueueDB()
        self.news_fetcher = news_fetcher or fetch_weekly_ai_news
        self.repo_fetcher = repo_fetcher
        if alerts is not None:
            self.alerts = alerts
        elif isinstance(getattr(assistant, "alerts", None), AdminAlertManager):
            self.alerts = assistant.alerts
        else:
            settings_obj = getattr(assistant, "settings", None)
            secrets = (
                getattr(settings_obj, "gemini_api_key", ""),
                getattr(settings_obj, "bot_token", ""),
            )
            self.alerts = AdminAlertManager(owner_id, secrets=secrets)
        self.scheduler = AsyncIOScheduler(timezone=TIMEZONE_NAME)
        self._is_running = False
        self._sent_media_urls_mem: set[str] = set()
        self._last_media_source_mem: Optional[str] = None
        self._catch_up_lock = asyncio.Lock()

    def _resolve_special_channel(self) -> Any:
        chan = getattr(getattr(self.assistant, "channel_store", None), "channel_id", None)
        return chan or DEFAULT_SPECIAL_CHANNEL

    async def _generate_unified_post(
        self,
        *,
        topic: str,
        fallback_raw: str,
        post_type: str = "auto",
        target_date: str = "",
        category: str = "",
        use_ai: bool = True,
    ) -> Tuple[str, str]:
        """Generate and validate a post in the unified @Jumanazarov_Coder style with safe fallback."""
        clean_topic = to_new_uzbek_alphabet(topic)
        raw_ai: Any = None

        if use_ai:
            try:
                if target_date and hasattr(self.assistant, "generate_special_channel_post"):
                    res = self.assistant.generate_special_channel_post(
                        topic=clean_topic,
                        post_type=post_type,
                        target_date=target_date,
                    )
                    if inspect.isawaitable(res):
                        raw_ai = await res
                elif hasattr(self.assistant, "generate_channel_post"):
                    res = self.assistant.generate_channel_post(clean_topic)
                    if inspect.isawaitable(res):
                        raw_ai = await res

                if isinstance(raw_ai, str) and raw_ai.strip():
                    is_valid, formatted_ai, issues = validate_unified_brand_post(
                        raw_ai,
                        post_type=post_type,
                        require_code_block=(post_type == "code"),
                        min_emojis=5,
                    )
                    if is_valid:
                        return formatted_ai, "gemini"
                    logger.warning(
                        f"AI draft failed unified validation ({issues}), using curated fallback."
                    )
            except Exception as exc:
                logger.warning(f"AI generation error ({exc}), using curated fallback.")
                alert_kind = classify_gemini_alert_type(exc)
                if alert_kind:
                    title = (
                        "Gemini API limiti tugadi (429 / quota)."
                        if alert_kind == "gemini_limit"
                        else "Gemini API javob vaqti tugadi (timeout)."
                    )
                    await self.alerts.send_alert(self.bot, alert_kind, title, str(exc))

        _, fallback_html, _ = validate_unified_brand_post(
            fallback_raw,
            post_type=post_type,
            require_code_block=(post_type == "code"),
            min_emojis=5,
        )
        return fallback_html, "fallback"

    async def publish_next(
        self,
        dry_run: bool = False,
        *,
        use_ai: bool = True,
        only_if_not_posted_today: bool = False,
        target_date_str: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publishes or dry-runs the next pending post from the 20:00 daily queue."""
        effective_date = target_date_str or datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        if not dry_run and only_if_not_posted_today and self.db.has_daily_post_for_date(effective_date):
            msg = f"⏭ Dublikat bloklandi: {effective_date} uçun 20:00 kunlik post allaqaçon çiqarilgan."
            logger.info(msg)
            return False, msg, None

        post = self.db.get_next_pending()
        if not post:
            msg = "⚠️ Navbatda eʼlon qilinmagan post qolmadi (barça 30 ta post çiqarilgan)."
            logger.warning(msg)
            return False, msg, None

        day_number = post["day_number"]
        category = post["category"]
        topic = to_new_uzbek_alphabet(post["topic"])
        raw_content = post["content_html"]

        if dry_run:
            is_valid, final_html, issues = validate_unified_brand_post(
                raw_content,
                post_type="auto",
                require_code_block=False,
                min_emojis=5,
            )
            if not is_valid:
                err_msg = f"HTML formatlaş xatoliklari: {', '.join(issues)}"
                logger.error(f"Post #{day_number} invalid HTML: {err_msg}")
                return False, err_msg, post
            logger.info(f"[DRY-RUN] Post #{day_number} is valid and ready to publish.")
            return True, f"[DRY-RUN] Post #{day_number} tayyor", {
                "day_number": day_number,
                "category": category,
                "topic": topic,
                "html": final_html,
            }

        chan = getattr(getattr(self.assistant, "channel_store", None), "channel_id", None)
        if not chan:
            err_msg = "⚠️ Kanal ulanmagan! Avval /setchannel orqali kanalni ulang."
            logger.error(err_msg)
            return False, err_msg, post

        final_html, source = await self._generate_unified_post(
            topic=topic,
            fallback_raw=raw_content,
            post_type="auto",
            category=category,
            use_ai=use_ai,
        )

        try:
            sent_msg = await self.bot.send_message(
                chat_id=chan,
                text=final_html,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )

            self.db.mark_published(day_number, post_date=effective_date)
            post_link = _build_channel_post_link(sent_msg, chan)
            logger.info(
                f"✅ Post #{day_number} ({source}) successfully published to channel {chan} at 20:00 Tashkent time."
            )

            link_line = (
                f'🔗 <b>Havola:</b> <a href="{post_link}">Kanaldagi postni oçiş</a>\n\n'
                if post_link
                else "\n"
            )
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"🚀 <b>Post #{day_number} kanalga muvaffaqiyatli çiqarildi! (20:00 | {source})</b>\n"
                        f"📌 <i>{topic}</i>\n{link_line}{final_html}"
                    ),
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as e_notify:
                logger.warning(f"Failed to notify owner about published post: {e_notify}")

            return True, f"✅ Post #{day_number} kanalga muvaffaqiyatli çiqarildi!", {
                **post,
                "topic": topic,
                "html": final_html,
                "source": source,
                "post_link": post_link,
            }

        except Exception as e_pub:
            err_text = str(e_pub)
            logger.error(f"❌ Failed to publish post #{day_number} to channel: {err_text}")
            self.db.mark_failed(day_number, err_text)

            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>20:00 postini #{day_number} çiqarişda xatolik yuz berdi:</b>\n<code>{err_text}</code>",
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
        """Generate and validate a December 2026 special post in unified brand style."""
        return await self._generate_unified_post(
            topic=post["topic"],
            fallback_raw=post["fallback_html"],
            post_type=post["post_type"],
            target_date=post["target_date"],
            use_ai=use_ai,
        )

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
            return False, f"❌ {target_date} sanasi uçun rejalaştirilgan post topilmadi.", None

        send_claimed = self.db.claim_special_post_for_send(target_date)
        if not send_claimed:
            return False, f"⚠️ {target_date} posti allaqaçon kanalga çiqarilgan!", post

        is_valid, final_html, _ = validate_unified_brand_post(
            candidate_html,
            post_type=send_claimed["post_type"],
            require_code_block=(send_claimed["post_type"] == "code"),
            min_emojis=5,
        )
        if not is_valid:
            _, final_html, _ = validate_unified_brand_post(
                send_claimed["fallback_html"],
                post_type=send_claimed["post_type"],
                require_code_block=(send_claimed["post_type"] == "code"),
                min_emojis=5,
            )

        chan = self._resolve_special_channel()
        topic_clean = to_new_uzbek_alphabet(send_claimed["topic"])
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
                    "Kodli post (Python)" if send_claimed["post_type"] == "code" else "Muhandislik maqolasi + kod"
                )
                link_line = (
                    f'🔗 <b>Havola:</b> <a href="{post_link}">Kanaldagi postni oçiş</a>'
                    if post_link
                    else f"📢 <b>Kanal:</b> <code>{chan}</code>"
                )
                notify_text = (
                    f"🚀 <b>23:00 Maxsus post kanalga avtomatik joylandi!</b>\n"
                    f"📅 <b>Sana:</b> <code>{target_date}</code> | 🏷 <b>Tur:</b> <i>{type_label}</i>\n"
                    f"📌 <b>Mavzu:</b> <i>{topic_clean}</i>\n"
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

            return True, f"✅ {target_date} posti kanalga muvaffaqiyatli çiqarildi!", {
                "target_date": target_date,
                "post_type": send_claimed["post_type"],
                "topic": topic_clean,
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
                            f"❌ <b>23:00 ({target_date}) postini kanalga joylaşda xatolik:</b>\n"
                            f"<code>{err_text}</code>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            return False, f"Kanalga yuborişda xatolik: {err_text}", send_claimed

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
            return False, f"Bugun ({today_str}) uçun 23:00 maxsus posti rejalaştirilmagan.", None

        topic_clean = to_new_uzbek_alphabet(post["topic"])
        if dry_run:
            candidate = post.get("draft_html") or post["fallback_html"]
            is_valid, final_html, issues = validate_unified_brand_post(
                candidate,
                post_type=post["post_type"],
                require_code_block=(post["post_type"] == "code"),
                min_emojis=5,
            )
            msg = (
                f"[DRY-RUN] {today_str} ({post['post_type']}) tayyor"
                if is_valid
                else f"[DRY-RUN] {today_str} xatoliklar: {', '.join(issues)}"
            )
            return is_valid, msg, {
                "target_date": today_str,
                "post_type": post["post_type"],
                "topic": topic_clean,
                "status": post["status"],
                "html": final_html,
                "issues": issues,
            }

        # Atomic duplicate guard: only 1 worker/trigger per date can ever claim generation
        claimed = self.db.claim_special_post_for_generation(today_str)
        if not claimed:
            msg = (
                f"⏭ Dublikat bloklandi: {today_str} uçun post allaqaçon generatsiya qilingan "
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
            return False, f"❌ {target_date} sanasi uçun rejalaştirilgan post topilmadi.", None

        candidate = post.get("draft_html") or post["fallback_html"]
        return await self._publish_special_to_channel(
            target_date,
            candidate,
            source="manual",
            notify_owner=False,
        )

    async def _run_guarded_job(self, job_id: str, coro: Awaitable[Any]) -> None:
        try:
            await coro
        except Exception as exc:
            logger.error(f"❌ Scheduled job '{job_id}' failed: {exc}")
            await self.alerts.send_alert(
                self.bot,
                f"scheduler_error:{job_id}",
                f"Scheduler vazifasi xato berdi: {job_id}",
                str(exc),
            )

    async def catch_up_missed_posts(
        self,
        now: Optional[datetime] = None,
        *,
        use_ai: bool = True,
    ) -> Dict[str, Any]:
        """Check and publish overdue unsent 20:00 daily queue and 23:00 /special posts idempotently."""
        async with self._catch_up_lock:
            now_dt = now.astimezone(TZ_TASHKENT) if now is not None else datetime.now(TZ_TASHKENT)
            today_str = now_dt.strftime("%Y-%m-%d")
            yesterday_str = (now_dt - timedelta(days=1)).strftime("%Y-%m-%d")

            result: Dict[str, Any] = {
                "daily_published": False,
                "daily_target_date": None,
                "special_published": [],
                "special_skipped": [],
                "idea_published": False,
                "idea_target_date": None,
            }

            # 1. Daily 20:00 queue catch-up (at most 1 post per calendar target date)
            daily_target: Optional[str] = None
            if now_dt.hour >= 20:
                if not self.db.has_daily_post_for_date(today_str):
                    daily_target = today_str
            else:
                if not self.db.has_daily_post_for_date(yesterday_str):
                    daily_target = yesterday_str

            if daily_target is not None:
                result["daily_target_date"] = daily_target
                ok, msg, _ = await self.publish_next(
                    dry_run=False,
                    use_ai=use_ai,
                    only_if_not_posted_today=True,
                    target_date_str=daily_target,
                )
                if ok:
                    result["daily_published"] = True
                    logger.info(f"🔁 Catch-up published missed 20:00 daily post for {daily_target}.")
                else:
                    logger.info(f"ℹ️ Catch-up skipped 20:00 daily post for {daily_target}: {msg}")

            # 2. Special 23:00 posts catch-up (yesterday always overdue; today if hour >= 23)
            overdue_special_dates = [yesterday_str]
            if now_dt.hour >= 23:
                overdue_special_dates.append(today_str)

            overdue_specials = self.db.get_overdue_special_posts(overdue_special_dates)
            for sp in overdue_specials:
                sp_date = sp["target_date"]
                ok, msg, _ = await self.trigger_special_post(
                    target_date=sp_date,
                    dry_run=False,
                    use_ai=use_ai,
                )
                if ok:
                    result["special_published"].append(sp_date)
                    logger.info(f"🔁 Catch-up published missed 23:00 special post for {sp_date}.")
                else:
                    result["special_skipped"].append(sp_date)
                    logger.info(f"ℹ️ Catch-up skipped 23:00 special post for {sp_date}: {msg}")

            # 3. AI Portfolio 20 ideas catch-up (Tuesday/Thursday at 18:30 Asia/Tashkent)
            yesterday_dt = now_dt - timedelta(days=1)
            idea_target: Optional[str] = None
            if now_dt.weekday() in (1, 3) and (now_dt.hour, now_dt.minute) >= (18, 30):
                if not self.db.has_portfolio_idea_for_date(today_str):
                    idea_target = today_str
            elif yesterday_dt.weekday() in (1, 3):
                if not self.db.has_portfolio_idea_for_date(yesterday_str):
                    idea_target = yesterday_str

            if idea_target is not None:
                result["idea_target_date"] = idea_target
                ok, msg, _ = await self.publish_next_idea(
                    use_ai=use_ai,
                    only_if_not_posted_today=True,
                    target_date_str=idea_target,
                )
                if ok:
                    result["idea_published"] = True
                    logger.info(f"🔁 Catch-up published missed 18:30 portfolio idea for {idea_target}.")
                else:
                    logger.info(f"ℹ️ Catch-up skipped 18:30 portfolio idea for {idea_target}: {msg}")

            return result

    async def _daily_job(self) -> None:
        """Triggered daily at 20:00 Asia/Tashkent by APScheduler."""
        today_str = datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        logger.info("⏰ 20:00 Asia/Tashkent job triggered! Publishing next queue post...")
        await self._run_guarded_job(
            "daily_channel_post_2000",
            self.publish_next(
                dry_run=False,
                use_ai=True,
                only_if_not_posted_today=True,
                target_date_str=today_str,
            ),
        )
        await self._run_guarded_job("catch_up_missed_posts", self.catch_up_missed_posts())

    async def _special_december_job(self) -> None:
        """Triggered daily at 23:00 Asia/Tashkent; generates and directly publishes on the 11 Dec 2026 dates."""
        today_str = datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        logger.info(f"⏰ 23:00 Asia/Tashkent check running for {today_str}...")
        await self._run_guarded_job(
            "december_special_post_2300",
            self.trigger_special_post(target_date=today_str, dry_run=False, use_ai=True),
        )
        await self._run_guarded_job("catch_up_missed_posts", self.catch_up_missed_posts())

    async def _weekly_digest_job(self) -> None:
        """Triggered every Sunday at 21:00 Asia/Tashkent by APScheduler."""
        logger.info("⏰ Sunday 21:00 Asia/Tashkent weekly AI digest triggered...")
        await self._run_guarded_job(
            "weekly_ai_news_digest",
            self.publish_weekly_digest(dry_run=False, use_ai=True),
        )

    async def _weekly_quiz_job(self) -> None:
        """Triggered every Wednesday at 19:00 Asia/Tashkent by APScheduler."""
        logger.info("⏰ Wednesday 19:00 Asia/Tashkent quiz poll triggered...")
        await self._run_guarded_job(
            "weekly_quiz_wednesday_1900",
            self.publish_next_poll("quiz"),
        )

    async def _weekly_regular_poll_job(self) -> None:
        """Triggered every Saturday at 19:00 Asia/Tashkent by APScheduler."""
        logger.info("⏰ Saturday 19:00 Asia/Tashkent community poll triggered...")
        await self._run_guarded_job(
            "weekly_poll_saturday_1900",
            self.publish_next_poll("regular"),
        )

    async def _weekly_repo_spotlight_job(self) -> None:
        """Triggered every Friday at 19:00 Asia/Tashkent by APScheduler."""
        logger.info("⏰ Friday 19:00 Asia/Tashkent GitHub repo spotlight triggered...")
        await self._run_guarded_job(
            "weekly_github_repo_spotlight",
            self.publish_next_repo_spotlight(dry_run=False, use_github_api=True),
        )

    async def select_next_repo(
        self,
        *,
        use_github_api: bool = True,
    ) -> Optional[RepoSpotlight]:
        """Select the next unsent open-source Python/AI Engineering repository."""
        sent_repos = self.db.get_sent_repo_names()
        return await select_next_repo_spotlight(
            sent_repos,
            use_github_api=use_github_api,
            url_fetcher=self.repo_fetcher,
        )

    async def publish_next_repo_spotlight(
        self,
        *,
        dry_run: bool = False,
        use_github_api: bool = True,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publish (or preview) 1 unsent '1 daqiqalik GitHub topilmasi' post to the channel."""
        repo = await self.select_next_repo(use_github_api=use_github_api)
        if not repo:
            msg = "⚠️ Repo bankidagi barça repozitoriylar allaqaçon yuborilgan."
            logger.warning(msg)
            return False, msg, None

        html_out = format_repo_spotlight_html(repo)
        payload: Dict[str, Any] = {
            "repo_full_name": repo.repo_full_name,
            "url": repo.url,
            "install_cmd": repo.install_cmd,
            "stars": repo.stars,
            "source_mode": repo.source_mode,
            "html": html_out,
        }
        if dry_run:
            return True, f"[DRY-RUN] GitHub topilmasi tayyor: {repo.repo_full_name}", payload

        chan = self._resolve_special_channel()
        try:
            sent_msg = await self.bot.send_message(
                chat_id=chan,
                text=html_out,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            msg_id = getattr(sent_msg, "message_id", None)
            post_link = _build_channel_post_link(sent_msg, chan)
            self.db.record_sent_repo(
                repo_full_name=repo.repo_full_name,
                url=repo.url,
                install_cmd=repo.install_cmd,
                stars=repo.stars,
                source_mode=repo.source_mode,
                message_id=msg_id,
                channel_id=str(chan),
            )
            payload["post_link"] = post_link
            payload["message_id"] = msg_id

            link_line = (
                f'\n🔗 <b>Havola:</b> <a href="{post_link}">Kanalda köriş</a>'
                if post_link
                else f"\n📢 <b>Kanal:</b> <code>{chan}</code>"
            )
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"📦 <b>GitHub topilmasi kanalga joylandi!</b>\n"
                        f"🔹 <b>Repo:</b> <code>{repo.repo_full_name}</code> | "
                        f"⚙️ <b>Manba:</b> <code>{repo.source_mode}</code>{link_line}"
                    ),
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as exc_notify:
                logger.warning(f"Failed to notify owner after repo spotlight: {exc_notify}")

            return True, f"✅ GitHub topilmasi ({repo.repo_full_name}) kanalga çiqarildi!", payload
        except Exception as exc:
            err_text = str(exc)
            logger.error(f"❌ Failed to publish repo spotlight {repo.repo_full_name}: {err_text}")
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>GitHub topilmasi ({repo.repo_full_name}) xatoligi:</b>\n<code>{err_text}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            return False, f"Xatolik: {err_text}", payload

    def _extract_digest_title(self, html_text: str, digest_number: int) -> str:
        first_line = (html_text or "").strip().splitlines()[0] if (html_text or "").strip() else ""
        plain = re.sub(r"<[^>]+>", "", first_line).strip()
        return plain or f"🔥 AI Dayjest #{digest_number:02d}"

    async def build_weekly_digest(
        self,
        *,
        use_ai: bool = True,
        report: Optional[WeeklyDigestReport] = None,
        emit_alerts: bool = True,
    ) -> Tuple[int, str, str, str, WeeklyDigestReport]:
        """Fetch verified AI Engineering sources and build a concise, deduped <=3800-char digest."""
        digest_number = self.db.get_next_digest_number()
        active_report = report if report is not None else await self.news_fetcher()
        if (
            emit_alerts
            and active_report.total_sources > 0
            and active_report.ok_sources * 2 < active_report.total_sources
        ):
            failed_cnt = active_report.total_sources - active_report.ok_sources
            await self.alerts.send_alert(
                self.bot,
                "digest_sources_low",
                "Haftalik dayjest manbalarining yarmidan köpi işlamadi.",
                f"Işlamagan: {failed_cnt}/{active_report.total_sources} (faol: {active_report.ok_sources})",
            )
        seen_urls, seen_topics = self.db.get_published_digest_history()
        news_context = active_report.to_prompt_context(
            seen_urls=seen_urls,
            seen_topics=seen_topics,
        )
        history_lines = sorted(seen_topics)[:20] + sorted(seen_urls)[:20]
        seen_history_context = "\n".join(history_lines)

        if use_ai and hasattr(self.assistant, "generate_weekly_digest"):
            try:
                fn = self.assistant.generate_weekly_digest
                call_kwargs: Dict[str, Any] = {
                    "digest_number": digest_number,
                    "news_context": news_context,
                }
                sig_params = inspect.signature(fn).parameters
                if "seen_history_context" in sig_params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
                ):
                    call_kwargs["seen_history_context"] = seen_history_context
                res = fn(**call_kwargs)
                raw_ai = await res if inspect.isawaitable(res) else res
                if isinstance(raw_ai, str) and raw_ai.strip():
                    is_valid, formatted_ai, issues = validate_weekly_digest_html(
                        raw_ai,
                        digest_number=digest_number,
                        max_chars=DIGEST_HARD_MAX_CHARS,
                        recommended_max_chars=DIGEST_RECOMMENDED_MAX_CHARS,
                    )
                    if is_valid:
                        return (
                            digest_number,
                            self._extract_digest_title(formatted_ai, digest_number),
                            formatted_ai,
                            "gemini",
                            active_report,
                        )
                    logger.warning(
                        f"Weekly digest AI draft failed validation ({issues}), using grounded fallback."
                    )
            except Exception as exc:
                logger.warning(f"Weekly digest AI error ({exc}), using grounded fallback.")
                if emit_alerts:
                    alert_kind = classify_gemini_alert_type(exc)
                    if alert_kind:
                        title = (
                            "Gemini API limiti tugadi (429 / quota)."
                            if alert_kind == "gemini_limit"
                            else "Gemini API javob vaqti tugadi (timeout)."
                        )
                        await self.alerts.send_alert(self.bot, alert_kind, title, str(exc))

        fallback_html = build_digest_fallback_html(
            digest_number,
            active_report,
            max_chars=DIGEST_RECOMMENDED_MAX_CHARS,
            seen_urls=seen_urls,
            seen_topics=seen_topics,
        )
        fallback_html = enforce_telegram_length_limit(fallback_html, max_chars=DIGEST_HARD_MAX_CHARS)
        return (
            digest_number,
            self._extract_digest_title(fallback_html, digest_number),
            fallback_html,
            "fallback",
            active_report,
        )

    async def publish_weekly_digest(
        self,
        *,
        dry_run: bool = False,
        use_ai: bool = True,
        report: Optional[WeeklyDigestReport] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Build and publish (or preview) the Weekly AI Engineering Digest (#XX)."""
        digest_number, title, final_html, source_mode, active_report = await self.build_weekly_digest(
            use_ai=use_ai,
            report=report,
            emit_alerts=(not dry_run),
        )

        payload = {
            "digest_number": digest_number,
            "title": title,
            "html": final_html,
            "source_mode": source_mode,
            "sources_ok": active_report.ok_sources,
            "sources_total": active_report.total_sources,
            "total_items": active_report.total_items,
            "char_count": len(final_html),
        }

        if dry_run:
            return True, f"[DRY-RUN] AI Dayjest #{digest_number:02d} tayyor", payload

        chan = self._resolve_special_channel()
        try:
            sent_msg = await self.bot.send_message(
                chat_id=chan,
                text=final_html,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            post_link = _build_channel_post_link(sent_msg, chan)
            self.db.record_weekly_digest(
                digest_number=digest_number,
                title=title,
                content_html=final_html,
                sources_ok=active_report.ok_sources,
                sources_total=active_report.total_sources,
                source_mode=source_mode,
                status="published",
            )
            seen_urls_before, seen_topics_before = self.db.get_published_digest_history()
            hist_items: list[dict[str, str]] = []
            for href in re.findall(r'href=["\'](https?://[^"\']+)["\']', final_html, re.IGNORECASE):
                if "github.com/jumanazarov-coder" in href.lower():
                    continue
                hist_items.append({"url": href, "title": ""})
            for chosen in select_top_news_items(
                active_report,
                limit=5,
                seen_urls=seen_urls_before,
                seen_topics=seen_topics_before,
            ):
                hist_items.append({"url": chosen.url, "title": chosen.title})
            self.db.record_weekly_digest_items(digest_number, hist_items)
            payload["post_link"] = post_link

            link_line = (
                f'🔗 <b>Havola:</b> <a href="{post_link}">Kanaldagi dayjestni oçiş</a>'
                if post_link
                else f"📢 <b>Kanal:</b> <code>{chan}</code>"
            )
            poll_summary = self.db.get_poll_results_summary()
            poll_block = f"\n\n{format_poll_results_html(poll_summary)}" if poll_summary else ""
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"🔥 <b>AI Dayjest #{digest_number:02d} kanalga joylandi!</b>\n"
                        f"📡 <b>Manbalar:</b> <code>{active_report.ok_sources}/{active_report.total_sources}</code> | "
                        f"📝 <b>Hajm:</b> <code>{len(final_html)}/{TELEGRAM_MESSAGE_LIMIT}</code> | "
                        f"⚙️ <b>Rejim:</b> <code>{source_mode}</code>\n"
                        f"{link_line}{poll_block}"
                    ),
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as exc_notify:
                logger.warning(f"Failed to notify owner after weekly digest: {exc_notify}")

            return True, f"✅ AI Dayjest #{digest_number:02d} kanalga muvaffaqiyatli çiqarildi!", payload
        except Exception as exc:
            err_text = str(exc)
            logger.error(f"❌ Failed to publish weekly digest #{digest_number:02d}: {err_text}")
            self.db.record_weekly_digest(
                digest_number=digest_number,
                title=title,
                content_html=final_html,
                sources_ok=active_report.ok_sources,
                sources_total=active_report.total_sources,
                source_mode=source_mode,
                status="failed",
                error_message=err_text,
            )
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>AI Dayjest #{digest_number:02d} çiqarişda xatolik:</b>\n<code>{err_text}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            return False, f"Xatolik: {err_text}", payload

    def get_next_poll_item(self, poll_type: str) -> Optional[PollItem]:
        """Return next unsent 'quiz' or 'regular' poll item without repeating sent questions."""
        sent_keys = self.db.get_sent_poll_keys(poll_type=poll_type)
        sent_questions = self.db.get_sent_poll_questions(poll_type=poll_type)
        return pick_next_unsent_poll(poll_type, sent_keys, sent_questions)

    async def publish_next_poll(
        self,
        poll_type: str,
        *,
        dry_run: bool = False,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publish the next unsent quiz or regular community poll to the channel via bot.send_poll."""
        item = self.get_next_poll_item(poll_type)
        if not item:
            label = "Quiz" if poll_type == "quiz" else "Jamoa sörovnomasi"
            msg = f"⚠️ {label} bankidagi barça savollar allaqaçon yuborilgan (takrorlanmaslik saqlandi)."
            logger.warning(msg)
            return False, msg, None

        payload: Dict[str, Any] = {
            "poll_key": item.poll_key,
            "poll_type": item.poll_type,
            "question": item.question,
            "options": list(item.options),
            "correct_option_id": item.correct_option_id,
            "explanation": item.explanation,
        }
        if dry_run:
            return True, f"[DRY-RUN] {item.poll_type} tayyor: {item.poll_key}", payload

        chan = self._resolve_special_channel()
        try:
            sent_msg = await send_poll_to_channel(self.bot, chan, item)
            tg_poll = getattr(sent_msg, "poll", None)
            tg_poll_id = getattr(tg_poll, "id", None)
            msg_id = getattr(sent_msg, "message_id", None)
            post_link = _build_channel_post_link(sent_msg, chan)

            recorded = self.db.record_sent_poll(
                poll_key=item.poll_key,
                poll_type=item.poll_type,
                question=item.question,
                options=list(item.options),
                correct_option_id=item.correct_option_id,
                explanation=item.explanation,
                telegram_poll_id=tg_poll_id,
                message_id=msg_id,
                channel_id=str(chan),
            )
            payload["telegram_poll_id"] = tg_poll_id
            payload["message_id"] = msg_id
            payload["post_link"] = post_link
            payload["recorded"] = recorded

            label = "Quiz" if item.poll_type == "quiz" else "Jamoa sörovnomasi"
            link_line = (
                f'\n🔗 <b>Havola:</b> <a href="{post_link}">Kanalda köriş</a>'
                if post_link
                else f"\n📢 <b>Kanal:</b> <code>{chan}</code>"
            )
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"✅ <b>{label} kanalga joylandi!</b>\n"
                        f"🔑 <b>ID:</b> <code>{item.poll_key}</code>\n"
                        f"❓ <i>{item.question}</i>{link_line}"
                    ),
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as exc_notify:
                logger.warning(f"Failed to notify owner after poll publish: {exc_notify}")

            return True, f"✅ {label} ({item.poll_key}) kanalga muvaffaqiyatli çiqarildi!", payload
        except Exception as exc:
            err_text = str(exc)
            logger.error(f"❌ Failed to publish poll {item.poll_key}: {err_text}")
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>Poll ({item.poll_key}) çiqarişda xatolik:</b>\n<code>{err_text}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            return False, f"Xatolik: {err_text}", payload

    def start(self) -> None:
        """Start APScheduler with daily 20:00, Dec 23:00, Sunday 21:00 digest, and Wed/Sat 19:00 polls."""
        if self._is_running:
            return

        # 1. Daily 20:00 Asia/Tashkent queue publisher
        self.scheduler.add_job(
            self._daily_job,
            trigger=CronTrigger(hour=20, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="daily_channel_post_2000",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 2. December 2026 23:00 autonomous publisher
        self.scheduler.add_job(
            self._special_december_job,
            trigger=CronTrigger(hour=23, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="december_special_post_2300",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 3. Sunday 21:00 Weekly AI Engineering Digest
        self.scheduler.add_job(
            self._weekly_digest_job,
            trigger=CronTrigger(day_of_week="sun", hour=21, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="weekly_ai_news_digest",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 4. Wednesday 19:00 Python / AI Engineering Quiz
        self.scheduler.add_job(
            self._weekly_quiz_job,
            trigger=CronTrigger(day_of_week="wed", hour=19, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="weekly_quiz_wednesday_1900",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 5. Saturday 19:00 Community Regular Poll
        self.scheduler.add_job(
            self._weekly_regular_poll_job,
            trigger=CronTrigger(day_of_week="sat", hour=19, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="weekly_poll_saturday_1900",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 6. Friday 19:00 '1 daqiqalik GitHub topilmasi'
        self.scheduler.add_job(
            self._weekly_repo_spotlight_job,
            trigger=CronTrigger(day_of_week="fri", hour=19, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="weekly_github_repo_spotlight",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 7. Auto SQLite DB backup (Mon, Wed, Fri, Sun at 23:30 Asia/Tashkent)
        self.scheduler.add_job(
            self._auto_db_backup_job,
            trigger=CronTrigger(
                day_of_week="mon,wed,fri,sun",
                hour=23,
                minute=30,
                second=0,
                timezone=TIMEZONE_NAME,
            ),
            id="auto_db_backup_2330",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 8. Daily 09:00 Asia/Tashkent real AI media news
        self.scheduler.add_job(
            self._daily_media_news_job,
            trigger=CronTrigger(hour=9, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="daily_media_news_0900",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 9. Daily 14:00 Asia/Tashkent real AI media news
        self.scheduler.add_job(
            self._daily_media_news_job,
            trigger=CronTrigger(hour=14, minute=0, second=0, timezone=TIMEZONE_NAME),
            id="daily_media_news_1400",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # 10. Tuesday & Thursday 18:30 Asia/Tashkent 'AI Portfolio: 20 ta ğoya'
        self.scheduler.add_job(
            self._portfolio_idea_job,
            trigger=CronTrigger(day_of_week="tue,thu", hour=18, minute=30, second=0, timezone=TIMEZONE_NAME),
            id="portfolio_idea_tue_thu_1830",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        self.scheduler.start()
        self._is_running = True
        logger.info(
            "📅 DailyChannelScheduler started: 09:00 & 14:00 media news + Tue/Thu 18:30 portfolio ideas + "
            "20:00 daily + 23:00 Dec + Sun 21:00 digest + Fri 19:00 repo + Wed 19:00 quiz + Sat 19:00 poll + "
            "Mon/Wed/Fri/Sun 23:30 auto-backup (Asia/Tashkent)."
        )

    async def _portfolio_idea_job(self) -> None:
        """Triggered every Tuesday and Thursday at 18:30 Asia/Tashkent."""
        today_str = datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        logger.info(f"⏰ Tue/Thu 18:30 Asia/Tashkent portfolio idea job triggered ({today_str})...")
        await self._run_guarded_job(
            "portfolio_idea_tue_thu_1830",
            self.publish_next_idea(
                use_ai=True,
                only_if_not_posted_today=True,
                target_date_str=today_str,
            ),
        )

    async def publish_next_idea(
        self,
        *,
        use_ai: bool = True,
        only_if_not_posted_today: bool = False,
        target_date_str: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Publish the next pending 'AI Portfolio: 20 ta ğoya' concept post to the channel."""
        effective_date = target_date_str or datetime.now(TZ_TASHKENT).strftime("%Y-%m-%d")
        if only_if_not_posted_today and self.db.has_portfolio_idea_for_date(effective_date):
            msg = f"⏭ Dublikat bloklandi: {effective_date} uçun portfolio ğoyasi allaqaçon çiqarilgan."
            logger.info(msg)
            return False, msg, None

        idea = self.db.get_next_idea()
        if not idea:
            msg = "⚠️ Barça 20 ta AI Portfolio ğoyasi allaqaçon çiqarilgan."
            logger.info(msg)
            return False, msg, None

        chan = getattr(getattr(self.assistant, "channel_store", None), "channel_id", None)
        if not chan:
            err_msg = "⚠️ Kanal ulanmagan! Avval /setchannel orqali kanalni ulang."
            logger.error(err_msg)
            return False, err_msg, idea

        source = "fallback"
        final_html = build_portfolio_idea_fallback_html(idea)
        if use_ai and hasattr(self.assistant, "generate_portfolio_idea_post"):
            try:
                res = self.assistant.generate_portfolio_idea_post(idea)
                raw_ai = await res if inspect.isawaitable(res) else res
                if isinstance(raw_ai, str) and raw_ai.strip():
                    converted = to_new_uzbek_alphabet(raw_ai.strip())
                    ok_html, cleaned, _ = validate_and_format_html(converted)
                    if ok_html and cleaned.strip():
                        final_html = enforce_telegram_length_limit(
                            cleaned,
                            max_chars=TELEGRAM_MESSAGE_LIMIT,
                        )
                        source = "gemini"
            except Exception as exc:
                logger.warning(f"AI generation error for portfolio idea #{idea['num']}: {exc}")
                alert_kind = classify_gemini_alert_type(exc)
                if alert_kind:
                    title = (
                        "Gemini API limiti tugadi (429 / quota)."
                        if alert_kind == "gemini_limit"
                        else "Gemini API javob vaqti tugadi (timeout)."
                    )
                    await self.alerts.send_alert(self.bot, alert_kind, title, str(exc))

        try:
            sent_msg = await self.bot.send_message(
                chat_id=chan,
                text=final_html,
                parse_mode="HTML",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            self.db.mark_idea_published(int(idea["id"]), post_date=effective_date)
            post_link = _build_channel_post_link(sent_msg, chan)
            logger.info(
                f"💡 Portfolio idea #{idea['num']}/20 ({source}) published to {chan}."
            )
            try:
                link_line = (
                    f'\n🔗 <b>Havola:</b> <a href="{post_link}">Kanalda köriş</a>'
                    if post_link
                    else f"\n📢 <b>Kanal:</b> <code>{chan}</code>"
                )
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=(
                        f"💡 <b>AI Portfolio #{idea['num']}/20 kanalga çiqarildi! ({source})</b>\n"
                        f"📌 <i>{html.escape(str(idea['title']))}</i>{link_line}"
                    ),
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as exc_notify:
                logger.warning(f"Failed to notify owner after portfolio idea publish: {exc_notify}")

            return True, f"✅ AI Portfolio ğoyasi #{idea['num']}/20 kanalga çiqarildi!", {
                **idea,
                "html": final_html,
                "source": source,
                "post_link": post_link,
                "channel": chan,
            }
        except Exception as exc:
            err_text = str(exc)
            logger.error(f"❌ Failed to publish portfolio idea #{idea['num']}: {err_text}")
            return False, f"Xatolik: {err_text}", idea

    async def _daily_media_news_job(self) -> None:
        """Triggered daily at 09:00 and 14:00 Asia/Tashkent to post 1 fresh real media news item."""
        logger.info("⏰ Daily real media news job (09:00/14:00 Asia/Tashkent) triggered...")
        await self._run_guarded_job("catch_up_missed_posts", self.catch_up_missed_posts())
        await self.publish_next_media_news(days=7, use_ai=True)

    async def publish_next_media_news(
        self,
        *,
        days: int = 7,
        use_ai: bool = True,
        url_fetcher: Optional[UrlFetcher] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Fetch 1 unsent real AI media news item, translate via Gemini if English, and send to channel safely."""
        try:
            seen_urls: set[str] = set(self._sent_media_urls_mem)
            if hasattr(self.db, "get_sent_media_news_urls"):
                seen_urls |= self.db.get_sent_media_news_urls()
            last_source: Optional[str] = self._last_media_source_mem
            if hasattr(self.db, "get_last_sent_media_news_source"):
                db_last_source = self.db.get_last_sent_media_news_source()
                if db_last_source:
                    last_source = db_last_source

            items = await fetch_media_news_items(
                days=days,
                limit=1,
                url_fetcher=url_fetcher,
                enrich_media=True,
                exclude_urls=seen_urls,
                last_source_name=last_source,
            )
            if not items:
                msg = "Yangi (hali yuborilmagan) real media yangilik topilmadi."
                logger.info(f"ℹ️ Media news skipped: {msg}")
                return False, msg, None

            item = items[0]
            gen = getattr(self.assistant, "generator", None) if use_ai else None
            post_html = await prepare_real_news_post_html(item, generator=gen)

            chan = self._resolve_special_channel()
            chan_str = str(chan).strip()
            target_chan: int | str = int(chan_str) if chan_str.lstrip("-").isdigit() else chan_str

            sent_kind, sent_msg = await send_news_media_post(
                self.bot,
                target_chan,
                post_html,
                media_url=item.media_url,
                media_type=item.media_type,
                thumbnail_url=item.thumbnail_url,
                duration_seconds=item.duration_seconds,
                article_url=item.url,
            )

            norm_u = (
                self.db.normalize_media_news_url(item.url)
                if hasattr(self.db, "normalize_media_news_url")
                else item.url.strip().lower()
            )
            if norm_u:
                self._sent_media_urls_mem.add(norm_u)
            self._last_media_source_mem = item.source_name
            if hasattr(self.db, "record_sent_media_news"):
                self.db.record_sent_media_news(
                    url=item.url,
                    title=item.title,
                    source_name=item.source_name,
                    media_type=sent_kind,
                    channel_id=str(chan),
                    message_id=getattr(sent_msg, "message_id", None),
                )

            logger.info(
                f"📰 Real media news sent to {chan} ({sent_kind}): {item.title[:80]} [{item.source_name}]"
            )
            return True, f"✅ Real media yangilik ({sent_kind}) kanalga yuborildi!", {
                "title": item.title,
                "url": item.url,
                "source_name": item.source_name,
                "media_type": sent_kind,
                "html": post_html,
                "channel": chan,
            }
        except Exception as exc:
            err_text = str(exc)
            logger.warning(f"⚠️ Scheduled media news job failed (skipped safely): {err_text}")
            return False, f"Xatolik (ötkazib yuborildi): {err_text}", None

    async def _auto_db_backup_job(self) -> None:
        """Triggered Mon/Wed/Fri/Sun at 23:30 Asia/Tashkent to send an SQLite snapshot to ADMIN_ID."""
        logger.info("⏰ Auto SQLite backup job (23:30 Asia/Tashkent) triggered...")
        await self.run_auto_backup(manual=False)

    async def run_auto_backup(
        self,
        *,
        manual: bool = False,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Create a safe SQLite snapshot via sqlite3 backup API, send it to ADMIN_ID, and remove temp file."""
        now_dt = datetime.now(TZ_TASHKENT)
        backup_name = f"auto_backup_content_queue_{now_dt.strftime('%Y-%m-%d_%H-%M')}.db"
        tmp_dir = Path(tempfile.mkdtemp(prefix="auto_db_backup_"))
        tmp_backup = tmp_dir / backup_name
        label = "Qölda zaxira (/test_backup)" if manual else "Avtomatik zaxira (23:30)"

        try:
            self.db.create_backup(tmp_backup)
            stats = self.db.get_backup_stats()
            size_bytes = tmp_backup.stat().st_size
            size_kb = size_bytes / 1024.0
            caption = (
                f"💾 <b>SQLite {label}</b>\n\n"
                f"🕒 <b>Vaqt:</b> <code>{now_dt.strftime('%Y-%m-%d %H:%M:%S')} (+05)</code>\n"
                f"📦 <b>Hajm:</b> <code>{size_kb:.1f} KB ({size_bytes} bayt)</code>\n"
                f"📊 <b>20:00 postlar:</b> yuborilgan <b>{stats['cq_published']}</b> | navbatda <b>{stats['cq_pending']}</b>\n"
                f"📅 <b>23:00 maxsus:</b> yuborilgan <b>{stats['sp_sent']}</b> | navbatda <b>{stats['sp_pending']}</b>\n"
                f"📰 <b>Dayjest:</b> <b>{stats.get('wd_published', 0)}</b> | "
                f"🧩 <b>Poll/Quiz:</b> <b>{stats.get('cp_total', 0)}</b> | "
                f"📦 <b>Repo:</b> <b>{stats.get('rs_total', 0)}</b>\n\n"
                f"<i>Kerak bölganda uşbu faylni <code>/import_db</code> bilan yuklang.</i>"
            )
            await self.bot.send_document(
                chat_id=self.owner_id,
                document=FSInputFile(tmp_backup, filename=backup_name),
                caption=caption,
                parse_mode="HTML",
            )
            logger.info(
                f"💾 Auto DB backup '{backup_name}' sent to owner {self.owner_id} ({size_bytes} bytes)."
            )
            return True, f"✅ Zaxira nusxa ({backup_name}) şaxsiy çatga yuborildi!", {
                "filename": backup_name,
                "size_bytes": size_bytes,
                "stats": stats,
                "temp_path": str(tmp_backup),
            }
        except Exception as exc:
            err_text = str(exc)
            logger.error(f"❌ Auto DB backup failed: {err_text}")
            try:
                await self.bot.send_message(
                    chat_id=self.owner_id,
                    text=f"❌ <b>Avtomatik baza zaxirasida xatolik:</b>\n<code>{html.escape(err_text)}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
            return False, f"Xatolik: {err_text}", None
        finally:
            try:
                if tmp_backup.exists():
                    os.remove(tmp_backup)
            except OSError as exc_rm:
                logger.warning(f"Failed to remove temp backup file {tmp_backup}: {exc_rm}")
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def shutdown(self) -> None:
        """Stop scheduler."""
        if self._is_running:
            self.scheduler.shutdown(wait=False)
            self._is_running = False
            logger.info("DailyChannelScheduler stopped.")
