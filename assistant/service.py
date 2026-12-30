from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Optional

from aiogram.exceptions import TelegramAPIError

from assistant.alerts import AdminAlertManager, classify_gemini_alert_type
from assistant.config import Settings
from assistant.db import ContentQueueDB
from assistant.gemini_client import (
    GeminiAuthError,
    GeminiClient,
    GeminiError,
    GeminiLimitError,
    GeminiTimeout,
    make_gemini_client,
)
from assistant.html_formatter import to_new_uzbek_alphabet
from assistant.language import detect_language
from assistant.prompts import (
    ASK_OWNER_TOKEN,
    SKIP_TOKEN,
    build_channel_post_prompt,
    build_comment_reply_prompt,
    build_image_prompt_for_topic,
    build_instagram_prompt,
    build_portfolio_idea_prompt,
    build_special_channel_post_prompt,
    build_system_prompt,
    build_user_prompt,
    build_weekly_digest_prompt,
)
from assistant.store import (
    ChannelStore,
    HistoryStore,
    RuntimeState,
    ScheduleStore,
    SeenMessages,
    ensure_private_dir,
)

logger = logging.getLogger("assistant")


class Outcome(str, Enum):
    previewed = "previewed"
    sent = "sent"
    duplicate = "duplicate"
    ignored_bot = "ignored_bot"
    no_connection = "no_connection"
    foreign_connection = "foreign_connection"
    connection_disabled = "connection_disabled"
    unsupported = "unsupported"
    owner_message = "owner_message"
    owner_active = "owner_active"
    debounced = "debounced"
    paused = "paused"
    limited = "limited"
    asked_owner = "asked_owner"
    skipped = "skipped"
    permission_denied = "permission_denied"
    error = "error"


@dataclass
class Preview:
    connection_id: str
    chat_id: int
    chat_name: str
    language: Optional[str]
    incoming: str
    reply: str
    note: str = ""


def print_preview(preview: Preview) -> None:
    lines = [
        "",
        "==================== PREVIEW (not sent) ====================",
        f"Chat: {preview.chat_name} (ID: {preview.chat_id})",
        f"Connection: {preview.connection_id} | Language: {preview.language or 'auto'}",
        f"Incoming: {preview.incoming}",
        f"Reply: {preview.reply}",
    ]
    if preview.note:
        lines.append(f"Note: {preview.note}")
    lines.append("============================================================")
    print("\n".join(lines), flush=True)


def describe(message: Any) -> Optional[str]:
    """Extract descriptive text from message or return None for service messages."""
    if message.text:
        return message.text

    caption = (message.caption or "").strip()
    caption_str = f" {caption}" if caption else ""

    if message.voice:
        return "[voice message]"
    if message.photo:
        return f"[photo]{caption_str}"
    if message.video:
        return f"[video]{caption_str}"
    if message.video_note:
        return "[video note]"
    if message.audio:
        return f"[audio]{caption_str}"
    if message.document:
        return f"[document]{caption_str}"
    if message.sticker:
        emoji = message.sticker.emoji or ""
        return f"[sticker] {emoji}".strip()
    if message.animation:
        return f"[GIF]{caption_str}"

    return None


def can_reply(connection: Any) -> bool:
    """Check if connection has can_reply permissions."""
    rights = getattr(connection, "rights", None)
    if rights is not None and hasattr(rights, "can_reply"):
        return bool(rights.can_reply)
    return bool(getattr(connection, "can_reply", False))


def read_profile(path: Path) -> str:
    """Read profile markdown file and strip HTML comments."""
    if not path.exists():
        return ""
    try:
        content = path.read_text(encoding="utf-8")
        # Strip HTML comments <!-- ... -->
        return re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL).strip()
    except OSError:
        return ""


def enforce_new_uzbek_post_processing(text: str, *, preserve_fenced_markdown: bool = True) -> str:
    """Enforce New Uzbek Latin alphabet on Gemini outputs while keeping Russian Cyrillic intact."""
    if not text:
        return text
    if detect_language(text) == "ru":
        return text
    return to_new_uzbek_alphabet(text, preserve_fenced_markdown=preserve_fenced_markdown)


_TURKISH_TO_UZ_LATIN = str.maketrans(
    {
        "Ş": "Sh",
        "ş": "sh",
        "Ç": "Ch",
        "ç": "ch",
        "Ğ": "G'",
        "ğ": "g'",
        "Ö": "O'",
        "ö": "o'",
        "Ü": "U",
        "ü": "u",
        "İ": "I",
        "ı": "i",
    }
)
_PROTECTED_SPAN_RE = re.compile(
    r"(```[\s\S]*?```|`[^`\n]+`|https?://\S+|@[A-Za-z0-9_]+|/[A-Za-z0-9_]+)"
)


def to_standard_uzbek_latin(text: str) -> str:
    """Convert any Turkish letters (ş, ç, ğ, ö, ü, ı) to standard Uzbek Latin while preserving code/URLs/handles/Cyrillic."""
    if not text:
        return text
    if detect_language(text) == "ru":
        return text
    parts = _PROTECTED_SPAN_RE.split(text)
    return "".join(
        part if i % 2 == 1 else part.translate(_TURKISH_TO_UZ_LATIN)
        for i, part in enumerate(parts)
    )


_REQUEST_ID_RE = re.compile(r"#(\d+)")


def _extract_request_id(text: str) -> Optional[int]:
    if not text:
        return None
    m = _REQUEST_ID_RE.search(text)
    return int(m.group(1)) if m else None


def _holding_reply_for_language(lang: Optional[str]) -> str:
    if lang == "ru":
        return "Сейчас уточню точный ответ и напишу вам."
    if lang == "en":
        return "I'll check the exact answer and get back to you shortly."
    return "Hozir aniq javobini tekshirib, sizga yozaman."


class Assistant:
    def __init__(
        self,
        settings: Settings,
        generator: Any,
        *,
        clock: Callable[[], float] = time.time,
        preview_sink: Callable[[Preview], None] = print_preview,
        sleep: Callable[[float], Any] = asyncio.sleep,
        db: Optional[ContentQueueDB] = None,
    ):
        self.settings = settings
        self.generator = generator
        self.clock = clock
        self.preview_sink = preview_sink
        self._sleep = sleep
        self.db = db

        data_dir = ensure_private_dir(settings.data_dir)
        self.history = HistoryStore(data_dir / "history.json", settings.history_limit)
        self.seen = SeenMessages(data_dir / "seen.json")
        self.state = RuntimeState(data_dir / "state.json")
        self.previews_path = data_dir / "previews.jsonl"
        self.channel_store = ChannelStore(data_dir / "channel.json")
        self.schedule_store = ScheduleStore(data_dir / "content_schedule.json")
        if self.settings.channel_id and not self.channel_store.channel_id:
            self.channel_store.channel_id = self.settings.channel_id
        if self.settings.discussion_chat_id and not self.channel_store.discussion_id:
            self.channel_store.discussion_id = self.settings.discussion_chat_id

        self.connections: Dict[str, Any] = {}
        self.outcomes: Deque[Outcome] = deque(maxlen=100)
        self.takeovers: Dict[int, float] = {}
        self.chat_locks: Dict[int, asyncio.Lock] = {}
        self._debounce_seq: Dict[str, int] = {}
        self._debounce_tasks: Dict[str, asyncio.Task[Outcome]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.last_error_notification: float = 0.0
        self.alerts = AdminAlertManager(
            settings.owner_id,
            clock=self.clock,
            secrets=(settings.gemini_api_key, settings.bot_token),
        )

    def _get_db(self) -> ContentQueueDB:
        if self.db is None:
            self.db = ContentQueueDB(self.settings.resolved_db_path)
        return self.db

    def _get_lock(self, chat_id: int) -> asyncio.Lock:
        if chat_id not in self.chat_locks:
            self.chat_locks[chat_id] = asyncio.Lock()
        return self.chat_locks[chat_id]

    def _cancel_debounce(self, hist_key: str) -> int:
        next_seq = self._debounce_seq.get(hist_key, 0) + 1
        self._debounce_seq[hist_key] = next_seq
        prev_task = self._debounce_tasks.pop(hist_key, None)
        if prev_task is not None and not prev_task.done():
            prev_task.cancel()
        return next_seq

    def cancel_all_debounces(self) -> None:
        """Cancel all pending debounce timers cleanly."""
        keys = set(self._debounce_tasks.keys())
        for hist_key in keys:
            self._cancel_debounce(hist_key)

    async def await_pending_debounces(self) -> None:
        """Await all currently scheduled debounce/background tasks."""
        while self._background_tasks:
            pending = list(self._background_tasks)
            await asyncio.gather(*pending, return_exceptions=True)

    def _track_background_task(self, task: asyncio.Task[Any], hist_key: str) -> None:
        self._background_tasks.add(task)

        def _on_done(done_task: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(done_task)
            if self._debounce_tasks.get(hist_key) is done_task:
                self._debounce_tasks.pop(hist_key, None)
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    logger.error(f"Unhandled error in debounce task for {hist_key}: {exc}")

        task.add_done_callback(_on_done)

    def _record_outcome(self, outcome: Outcome) -> Outcome:
        self.outcomes.append(outcome)
        return outcome

    def _append_preview_file(self, preview: Preview) -> None:
        try:
            line = json.dumps(asdict(preview), ensure_ascii=False) + "\n"
            ensure_private_dir(self.previews_path.parent)
            with open(self.previews_path, "a", encoding="utf-8") as f:
                f.write(line)
            if os.name != "nt":
                try:
                    self.previews_path.chmod(0o600)
                except OSError:
                    pass
        except OSError as e:
            logger.warning(f"Failed to append to previews.jsonl: {e}")

    async def _notify_owner(self, bot: Any, text: str) -> None:
        now = self.clock()
        if now - self.last_error_notification < 600:
            return
        self.last_error_notification = now
        try:
            await bot.send_message(chat_id=self.settings.owner_id, text=text)
        except Exception as e:
            logger.warning(f"Failed to notify owner: {e}")

    async def _notify_lead(self, bot: Any, preview: Preview, from_user: Any) -> None:
        """Send CRM lead card to private CRM channel or owner if enabled."""
        if not self.channel_store.notify_leads:
            return

        # Never send lead cards to the public channel!
        target_chat = self.channel_store.leads_channel_id
        if not target_chat:
            target_chat = str(self.settings.owner_id)
        elif self.channel_store.channel_id and str(target_chat).strip() == str(self.channel_store.channel_id).strip():
            target_chat = str(self.settings.owner_id)

        now_str = datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d %H:%M:%S")
        user_mention = preview.chat_name
        if from_user:
            if getattr(from_user, "username", None):
                user_mention = f"@{from_user.username}"
            else:
                uid = getattr(from_user, "id", None)
                fname = getattr(from_user, "first_name", "Mijoz")
                user_mention = f"{fname} (ID: <code>{uid}</code>)" if uid else fname

        lead_text = (
            f"🔔 <b>Yangi mijoz murojaati (CRM)!</b>\n\n"
            f"👤 <b>Mijoz:</b> {user_mention}\n"
            f"💬 <b>Xabar:</b> {preview.incoming}\n"
            f"🤖 <b>Bot javobi:</b> {preview.reply}\n"
            f"⏰ <b>Vaqt:</b> {now_str}"
        )
        try:
            await bot.send_message(
                chat_id=target_chat,
                text=lead_text,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.warning(f"Failed to forward lead to chat {target_chat}: {e}")

    def read_channel_rules(self) -> str:
        rules_path = getattr(self.settings, "channel_rules_path", None)
        if rules_path and rules_path.exists():
            try:
                return rules_path.read_text(encoding="utf-8")
            except OSError:
                pass
        return read_profile(self.settings.profile_path)

    async def generate_channel_post(self, topic: str, category: str = "") -> str:
        """Generate a Telegram channel post using the unified @Jumanazarov_Coder brand style."""
        profile = read_profile(self.settings.profile_path)
        rules = self.read_channel_rules()
        now_str = datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d %H:%M:%S")
        sys_p, usr_p = build_channel_post_prompt(
            profile,
            topic,
            now_str,
            channel_rules=rules,
            category=category,
        )
        raw = await self.generator.generate(sys_p, usr_p)
        return to_new_uzbek_alphabet(raw)

    async def generate_special_channel_post(
        self,
        topic: str,
        post_type: str,
        target_date: str,
    ) -> str:
        """Generate a December 2026 special post (type: 'code' or 'article') for automatic publishing."""
        profile = read_profile(self.settings.profile_path)
        rules = self.read_channel_rules()
        sys_p, usr_p = build_special_channel_post_prompt(
            profile,
            topic,
            post_type,
            target_date,
            channel_rules=rules,
        )
        raw = await self.generator.generate(sys_p, usr_p)
        return to_new_uzbek_alphabet(raw)

    async def generate_weekly_digest(
        self,
        digest_number: int,
        news_context: str,
        *,
        seen_history_context: str = "",
    ) -> str:
        """Generate a concise Weekly AI Engineering Digest (top 4-5 highlights, 1200-1800 chars) grounded in fetched sources."""
        profile = read_profile(self.settings.profile_path)
        rules = self.read_channel_rules()
        sys_p, usr_p = build_weekly_digest_prompt(
            profile,
            digest_number,
            news_context,
            channel_rules=rules,
            seen_history_context=seen_history_context,
        )
        raw = await self.generator.generate(sys_p, usr_p)
        return to_new_uzbek_alphabet(raw)

    async def generate_instagram_content(self, source_text: str) -> str:
        """Convert a topic or Telegram post into Instagram Reels/Carousel/Caption content."""
        profile = read_profile(self.settings.profile_path)
        rules = self.read_channel_rules()
        sys_p, usr_p = build_instagram_prompt(profile, source_text, channel_rules=rules)
        raw = await self.generator.generate(sys_p, usr_p)
        return to_new_uzbek_alphabet(raw or "", preserve_fenced_markdown=True)

    async def generate_portfolio_idea_post(self, idea: Dict[str, Any]) -> str:
        """Generate an 'AI Portfolio: 20 ta ğoya' Build in Public Telegram HTML post."""
        profile = read_profile(self.settings.profile_path)
        rules = self.read_channel_rules()
        sys_p, usr_p = build_portfolio_idea_prompt(profile, idea, channel_rules=rules)
        raw = await self.generator.generate(sys_p, usr_p)
        return to_new_uzbek_alphabet(raw or "")

    async def generate_channel_image_prompt(self, topic: str, post_text: str) -> str:
        """Generate an English Imagen 3 prompt matching the dark-mode poster template."""
        rules = self.read_channel_rules()
        sys_p, usr_p = build_image_prompt_for_topic(rules, topic, post_text)
        return await self.generator.generate(sys_p, usr_p)

    async def generate_channel_poster(self, prompt: str) -> bytes:
        """Generate the dark-mode poster bytes using Imagen 3."""
        if hasattr(self.generator, "generate_image"):
            return await self.generator.generate_image(prompt, aspect_ratio="1:1")
        raise GeminiError("Generator does not support image generation.")

    async def generate_comment_reply(
        self,
        post_context: str,
        comment_text: str,
        user_name: str,
    ) -> Optional[str]:
        """Generate a reply to a channel post comment."""
        profile = read_profile(self.settings.profile_path)
        sys_p, usr_p = build_comment_reply_prompt(profile, post_context, comment_text, user_name)
        reply = await self.generator.generate(sys_p, usr_p)
        if not reply or reply.strip() == SKIP_TOKEN:
            return None
        return enforce_new_uzbek_post_processing(reply.strip(), preserve_fenced_markdown=True)

    def on_business_connection(self, connection: Any) -> None:
        """Handle business connection update."""
        conn_id = getattr(connection, "id", "")
        self.connections[conn_id] = connection

        user_id = getattr(getattr(connection, "user", None), "id", None)
        if user_id != self.settings.owner_id:
            logger.warning(
                f"Business connection {conn_id} from foreign account {user_id} "
                f"(expected {self.settings.owner_id})."
            )
            return

        is_enabled = getattr(connection, "is_enabled", False)
        reply_ok = can_reply(connection)
        logger.info(
            f"Business connection {conn_id}: user={user_id} enabled={is_enabled} can_reply={reply_ok}"
        )

    async def on_business_message(self, bot: Any, message: Any) -> Outcome:
        """Process incoming business message through the 12-step lifecycle."""
        conn_id = getattr(message, "business_connection_id", None)
        if not conn_id:
            logger.warning("Dropping business_message without business_connection_id.")
            return self._record_outcome(Outcome.no_connection)

        chat_id = message.chat.id
        msg_id = message.message_id
        dup_key = f"{conn_id}:{chat_id}:{msg_id}"

        # 2. Duplicate check BEFORE any await
        if not self.seen.first_time(dup_key):
            logger.info(f"Skipping duplicate business_message: {dup_key}")
            return self._record_outcome(Outcome.duplicate)

        # 3. Check for bot senders
        if getattr(message, "sender_business_bot", None) or (
            message.from_user and message.from_user.is_bot
        ):
            logger.info(f"Ignoring bot sender in business_message chat_id={chat_id} msg_id={msg_id}")
            return self._record_outcome(Outcome.ignored_bot)

        # 4. Lookup connection
        conn = self.connections.get(conn_id)
        if not conn:
            try:
                conn = await bot.get_business_connection(conn_id)
                self.connections[conn_id] = conn
            except Exception as e:
                logger.warning(f"Failed to get business connection {conn_id}: {e}")
                return self._record_outcome(Outcome.no_connection)

        conn_user_id = getattr(getattr(conn, "user", None), "id", None)
        if conn_user_id != self.settings.owner_id:
            logger.warning(
                f"Ignoring foreign business connection {conn_id} "
                f"(user_id={conn_user_id}, expected={self.settings.owner_id})."
            )
            return self._record_outcome(Outcome.foreign_connection)

        if not getattr(conn, "is_enabled", False):
            logger.warning(f"Business connection {conn_id} is disabled; ignoring chat_id={chat_id}.")
            return self._record_outcome(Outcome.connection_disabled)

        # 5. Extract message text
        incoming_text = describe(message)
        if incoming_text is None:
            logger.info(f"Ignoring unsupported service business_message chat_id={chat_id} msg_id={msg_id}")
            return self._record_outcome(Outcome.unsupported)

        now = self.clock()
        hist_key = f"{conn_id}:{chat_id}"
        from_user = message.from_user
        sender_id = from_user.id if from_user else None
        sender_name = from_user.first_name if from_user else "Someone"
        chat_name = message.chat.title or sender_name

        # 6. Check if message is from owner
        if sender_id == self.settings.owner_id:
            self._cancel_debounce(hist_key)
            self.history.add(
                hist_key,
                role="owner",
                name="You",
                text=incoming_text,
                lang=None,
                ts=now,
            )
            takeover_seconds = self.settings.resolved_owner_takeover_seconds
            if takeover_seconds > 0:
                self.takeovers[chat_id] = now + takeover_seconds
            return self._record_outcome(Outcome.owner_message)

        # 7. Language detection and record other's message
        lang = detect_language(incoming_text)
        if lang is None:
            lang = self.history.last_language(hist_key)

        self.history.add(
            hist_key,
            role="other",
            name=sender_name,
            text=incoming_text,
            lang=lang,
            ts=now,
        )

        # 8. Fast-path block checks before waiting on debounce
        if self.state.paused:
            logger.info(f"DM skipped (paused) chat_id={chat_id}")
            return self._record_outcome(Outcome.paused)

        if self.state.limit_until > now:
            logger.info(f"DM skipped (rate limited until {self.state.limit_until:.0f}) chat_id={chat_id}")
            return self._record_outcome(Outcome.limited)

        takeover_until = self.takeovers.get(chat_id)
        if takeover_until is not None:
            if takeover_until > now:
                logger.info(
                    f"DM skipped (owner takeover active, {takeover_until - now:.1f}s left) chat_id={chat_id}"
                )
                return self._record_outcome(Outcome.owner_active)
            self.takeovers.pop(chat_id, None)

        # Debounce rapid consecutive messages per chat via tracked background task
        debounce_seconds = self.settings.debounce_seconds
        if debounce_seconds > 0:
            seq = self._cancel_debounce(hist_key)
            logger.info(
                f"Scheduled DM debounce chat_id={chat_id} conn_id={conn_id} "
                f"seq={seq} delay={debounce_seconds:.2f}s text_len={len(incoming_text)}"
            )
            task = asyncio.create_task(
                self._run_debounced_turn(
                    bot=bot,
                    conn_id=conn_id,
                    chat_id=chat_id,
                    chat_name=chat_name,
                    hist_key=hist_key,
                    from_user=from_user,
                    incoming_text=incoming_text,
                    lang=lang,
                    seq=seq,
                    delay=debounce_seconds,
                ),
                name=f"dm-debounce-{hist_key}-{seq}",
            )
            self._debounce_tasks[hist_key] = task
            self._track_background_task(task, hist_key)
            return self._record_outcome(Outcome.debounced)

        return await self._process_business_turn(
            bot=bot,
            conn_id=conn_id,
            chat_id=chat_id,
            chat_name=chat_name,
            hist_key=hist_key,
            from_user=from_user,
            incoming_text=incoming_text,
            lang=lang,
        )

    async def _run_debounced_turn(
        self,
        *,
        bot: Any,
        conn_id: str,
        chat_id: int,
        chat_name: str,
        hist_key: str,
        from_user: Any,
        incoming_text: str,
        lang: Optional[str],
        seq: int,
        delay: float,
    ) -> Outcome:
        await self._sleep(delay)

        if self._debounce_seq.get(hist_key) != seq:
            return Outcome.debounced

        logger.info(f"Debounce elapsed for chat_id={chat_id} seq={seq}; processing DM turn.")
        current_task = asyncio.current_task()
        if current_task is not None and self._debounce_tasks.get(hist_key) is current_task:
            self._debounce_tasks.pop(hist_key, None)

        return await self._process_business_turn(
            bot=bot,
            conn_id=conn_id,
            chat_id=chat_id,
            chat_name=chat_name,
            hist_key=hist_key,
            from_user=from_user,
            incoming_text=incoming_text,
            lang=lang,
        )

    async def _process_business_turn(
        self,
        *,
        bot: Any,
        conn_id: str,
        chat_id: int,
        chat_name: str,
        hist_key: str,
        from_user: Any,
        incoming_text: str,
        lang: Optional[str],
    ) -> Outcome:
        # 9. Check blocks inside chat lock
        lock = self._get_lock(chat_id)
        async with lock:
            now = self.clock()
            if self.state.paused:
                logger.info(f"DM turn skipped (paused) chat_id={chat_id}")
                return self._record_outcome(Outcome.paused)

            if self.state.limit_until > now:
                logger.info(f"DM turn skipped (rate limited) chat_id={chat_id}")
                return self._record_outcome(Outcome.limited)

            takeover_until = self.takeovers.get(chat_id)
            if takeover_until is not None:
                if takeover_until > now:
                    logger.info(
                        f"DM turn skipped (owner takeover active, {takeover_until - now:.1f}s left) chat_id={chat_id}"
                    )
                    return self._record_outcome(Outcome.owner_active)
                self.takeovers.pop(chat_id, None)

            # 10. Generate reply
            profile = read_profile(self.settings.profile_path)
            now_str = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
            system_prompt = build_system_prompt(profile, now_str)
            user_prompt = build_user_prompt(self.history.get(hist_key), lang)

            try:
                reply = await self.generator.generate(system_prompt, user_prompt)
            except GeminiLimitError as e:
                logger.warning(f"Gemini rate limit exceeded: {e.message}")
                if e.resets_at and e.resets_at > now:
                    self.state.limit_until = e.resets_at
                else:
                    self.state.limit_until = now + self.settings.limit_cooldown_minutes * 60
                await self.alerts.send_alert(
                    bot,
                    "gemini_limit",
                    "Gemini API limiti tugadi (429 / quota).",
                    e.message,
                )
                return self._record_outcome(Outcome.limited)
            except GeminiTimeout as e:
                logger.error(f"Gemini timeout: {e.message}")
                await self.alerts.send_alert(
                    bot,
                    "gemini_timeout",
                    "Gemini API javob vaqti tugadi (timeout).",
                    e.message,
                )
                return self._record_outcome(Outcome.error)
            except GeminiError as e:
                logger.error(
                    f"Gemini error (chat_id={chat_id}, model={self.settings.gemini_model}): {e.message}"
                )
                alert_kind = classify_gemini_alert_type(e)
                if alert_kind:
                    title = (
                        "Gemini API limiti tugadi (429 / quota)."
                        if alert_kind == "gemini_limit"
                        else "Gemini API javob vaqti tugadi (timeout)."
                    )
                    await self.alerts.send_alert(bot, alert_kind, title, e.message)
                elif self.settings.auto_send:
                    await self.alerts.send_alert(bot, "gemini_error", "Gemini API xatosi yuz berdi.", e.message)
                return self._record_outcome(Outcome.error)
            except Exception as e:
                logger.exception(
                    f"Unexpected Gemini generation error (chat_id={chat_id}, model={self.settings.gemini_model}): {e}"
                )
                return self._record_outcome(Outcome.error)

            # 10. Check if Gemini returned empty/None, escalated to owner, or explicitly skipped
            if reply is None or not str(reply).strip():
                logger.warning(
                    f"Gemini returned None/empty reply (chat_id={chat_id}, model={self.settings.gemini_model}); "
                    "not silently skipping."
                )
                return self._record_outcome(Outcome.error)

            reply_text = str(reply)
            if ASK_OWNER_TOKEN in reply_text:
                return await self._escalate_to_owner(
                    bot=bot,
                    conn_id=conn_id,
                    chat_id=chat_id,
                    chat_name=chat_name,
                    hist_key=hist_key,
                    from_user=from_user,
                    incoming_text=incoming_text,
                    lang=lang,
                    now=now,
                )

            if reply_text.strip() == SKIP_TOKEN:
                logger.info(f"Gemini returned [SKIP] for chat_id={chat_id} (text_len={len(incoming_text)}).")
                return self._record_outcome(Outcome.skipped)

            clean_reply = to_standard_uzbek_latin(reply_text.strip())
            preview = Preview(
                connection_id=conn_id,
                chat_id=chat_id,
                chat_name=chat_name,
                language=lang,
                incoming=incoming_text,
                reply=clean_reply,
            )

            # 11. Preview mode (AUTO_SEND=False)
            if not self.settings.auto_send:
                self.preview_sink(preview)
                self._append_preview_file(preview)
                await self._notify_lead(bot, preview, from_user)
                return self._record_outcome(Outcome.previewed)

            # 12. Auto-send mode (AUTO_SEND=True)
            # Re-check blocks in case owner typed during generation
            cur_now = self.clock()
            if self.takeovers.get(chat_id, 0.0) > cur_now:
                preview.note = "Owner became active during generation; reply suppressed."
                self.preview_sink(preview)
                return self._record_outcome(Outcome.owner_active)

            if self.state.paused:
                preview.note = "Bot was paused during generation; reply suppressed."
                self.preview_sink(preview)
                return self._record_outcome(Outcome.paused)

            # Re-verify connection with Telegram directly (not cache)
            try:
                fresh_conn = await bot.get_business_connection(conn_id)
                self.connections[conn_id] = fresh_conn
            except Exception as e:
                logger.warning(f"Could not re-verify connection {conn_id}: {e}")
                return self._record_outcome(Outcome.permission_denied)

            fresh_user_id = getattr(getattr(fresh_conn, "user", None), "id", None)
            if (
                fresh_user_id != self.settings.owner_id
                or not getattr(fresh_conn, "is_enabled", False)
                or not can_reply(fresh_conn)
            ):
                logger.warning(
                    f"Cannot auto-reply on conn_id={conn_id} chat_id={chat_id}: "
                    f"user_id={fresh_user_id} expected={self.settings.owner_id} "
                    f"enabled={getattr(fresh_conn, 'is_enabled', False)} can_reply={can_reply(fresh_conn)}"
                )
                preview.note = "Permission denied or connection disabled."
                self.preview_sink(preview)
                return self._record_outcome(Outcome.permission_denied)

            # Send message in chunks of <= 4000 characters
            try:
                chunk_size = 4000
                for i in range(0, len(clean_reply), chunk_size):
                    chunk = clean_reply[i : i + chunk_size]
                    await bot.send_message(
                        chat_id=chat_id,
                        text=chunk,
                        business_connection_id=conn_id,
                    )
                logger.info(
                    f"Sent DM reply chat_id={chat_id} conn_id={conn_id} len={len(clean_reply)}"
                )
            except TelegramAPIError as e:
                logger.error(f"Telegram API error when sending reply: {e}")
                return self._record_outcome(Outcome.error)

            # Record successfully sent reply in history
            self.history.add(
                hist_key,
                role="owner",
                name="You",
                text=clean_reply,
                lang=lang,
                ts=cur_now,
            )
            await self._notify_lead(bot, preview, from_user)
            return self._record_outcome(Outcome.sent)

    async def _escalate_to_owner(
        self,
        *,
        bot: Any,
        conn_id: str,
        chat_id: int,
        chat_name: str,
        hist_key: str,
        from_user: Any,
        incoming_text: str,
        lang: Optional[str],
        now: float,
    ) -> Outcome:
        db = self._get_db()
        client_username = getattr(from_user, "username", None) if from_user else None
        client_first_name = getattr(from_user, "first_name", None) if from_user else None
        client_name = client_first_name or chat_name or "Foydalanuvchi"
        client_label = f"@{client_username}" if client_username else client_name

        request_id = db.create_owner_question(
            connection_id=conn_id,
            chat_id=chat_id,
            hist_key=hist_key,
            client_name=client_name,
            client_username=client_username,
            question=incoming_text,
        )
        holding_text = _holding_reply_for_language(lang)
        owner_prompt = (
            f"❓ Mijoz savoli (#{request_id}, {client_label}): {incoming_text}\n\n"
            "Shu xabarga reply qilib javob yozing — men mijozga yetkazaman."
        )

        try:
            owner_msg = await bot.send_message(
                chat_id=self.settings.owner_id,
                text=owner_prompt,
            )
            owner_msg_id = getattr(owner_msg, "message_id", None)
            if isinstance(owner_msg_id, int):
                db.set_owner_question_message_id(request_id, owner_msg_id)
        except Exception as e:
            logger.error(f"Failed sending ASK_OWNER prompt #{request_id} to owner: {e}")

        preview = Preview(
            connection_id=conn_id,
            chat_id=chat_id,
            chat_name=chat_name,
            language=lang,
            incoming=incoming_text,
            reply=holding_text,
            note=f"Escalated to owner (#{request_id}).",
        )

        if not self.settings.auto_send:
            self.preview_sink(preview)
            self._append_preview_file(preview)
            return self._record_outcome(Outcome.asked_owner)

        cur_now = self.clock()
        if self.takeovers.get(chat_id, 0.0) > cur_now:
            preview.note = f"Escalated to owner (#{request_id}); owner became active, holding reply suppressed."
            self.preview_sink(preview)
            return self._record_outcome(Outcome.owner_active)

        if self.state.paused:
            preview.note = f"Escalated to owner (#{request_id}); bot paused, holding reply suppressed."
            self.preview_sink(preview)
            return self._record_outcome(Outcome.paused)

        try:
            await bot.send_message(
                chat_id=chat_id,
                text=holding_text,
                business_connection_id=conn_id,
            )
            self.history.add(
                hist_key,
                role="owner",
                name="You",
                text=holding_text,
                lang=lang,
                ts=cur_now,
            )
        except TelegramAPIError as e:
            logger.error(f"Telegram API error sending holding reply to chat {chat_id}: {e}")

        return self._record_outcome(Outcome.asked_owner)

    async def forward_owner_answer(
        self,
        bot: Any,
        *,
        reply_to_message_id: Optional[int],
        reply_to_text: str,
        answer_text: str,
    ) -> tuple[bool, str]:
        """Forward OWNER_ID's reply to the escalated client chat and record it in history."""
        cleaned = (answer_text or "").strip()
        if not cleaned:
            return False, ""

        db = self._get_db()
        question = db.get_owner_question_by_reply(
            owner_message_id=reply_to_message_id,
            request_id=_extract_request_id(reply_to_text),
        )
        if question is None:
            return False, ""

        if question.get("status") == "answered":
            return True, f"ℹ️ Savol #{question['id']} ga avval javob yuborilgan."

        try:
            chunk_size = 4000
            for i in range(0, len(cleaned), chunk_size):
                chunk = cleaned[i : i + chunk_size]
                await bot.send_message(
                    chat_id=int(question["chat_id"]),
                    text=chunk,
                    business_connection_id=str(question["connection_id"]),
                )
        except TelegramAPIError as e:
            logger.error(f"Failed forwarding owner answer #{question['id']} to client: {e}")
            return True, f"⚠️ Javobni mijozga yuborib bo'lmadi: {e}"

        self.history.add(
            str(question["hist_key"]),
            role="owner",
            name="You",
            text=cleaned,
            lang=detect_language(cleaned),
            ts=self.clock(),
        )
        db.mark_owner_question_answered(int(question["id"]), cleaned)
        return True, "✅ Javob mijozga yuborildi."

    def pause(self) -> None:
        self.cancel_all_debounces()
        self.state.paused = True

    def resume(self) -> None:
        self.state.paused = False
        self.state.limit_until = 0.0
        self.takeovers.clear()

    def status_text(self) -> str:
        mode = "AUTO-SEND (replies are sent automatically)" if self.settings.auto_send else "PREVIEW (replies are only logged, not sent)"
        now = self.clock()
        if self.state.paused:
            state_str = "PAUSED"
        elif self.state.limit_until > now:
            state_str = f"RATE LIMITED (until {datetime.fromtimestamp(self.state.limit_until).strftime('%H:%M:%S')})"
        else:
            state_str = "RUNNING"

        active_takeovers = sum(1 for exp in self.takeovers.values() if exp > now)
        chan_str = self.channel_store.channel_id or "Not configured"
        leads_str = "Enabled" if self.channel_store.notify_leads else "Disabled"
        comments_str = "Enabled" if self.channel_store.reply_comments else "Disabled"

        return (
            f"🤖 Assistant Status:\n"
            f"- Mode: {mode}\n"
            f"- State: {state_str}\n"
            f"- Gemini Model: {self.settings.gemini_model}\n"
            f"- Known chats: {self.history.chat_count()}\n"
            f"- Active takeovers: {active_takeovers}\n"
            f"- Channel: {chan_str}\n"
            f"- Channel Leads: {leads_str}\n"
            f"- Channel Comments: {comments_str}"
        )

    def _format_takeover_duration(self) -> str:
        seconds = self.settings.resolved_owner_takeover_seconds
        if self.settings.owner_takeover_seconds is not None or seconds < 60:
            return f"{seconds:g} soniya"
        return f"{self.settings.owner_takeover_minutes:g} daqiqa"

    def start_text(self) -> str:
        mode_str = "Avtomatik yuborish (AUTO-SEND)" if self.settings.auto_send else "Ko'rib chiqish (PREVIEW - xabarlar yuborilmaydi, faqat logda ko'rinadi)"
        status_str = "Pauzada" if self.state.paused else "Faol"

        return (
            "Assalomu alaykum!\n\n"
            "Bu sizning shaxsiy Telegram Business yordamchi botingiz. "
            "U Telegram akkauntingizga kelgan xabarlarga sizning nomingizdan va sizning uslubingizda javob tayyorlaydi.\n\n"
            f"📌 Hozirgi holat:\n"
            f"- Rejim: {mode_str}\n"
            f"- Holat: {status_str}\n\n"
            "⚙️ Akkauntga qanday ulanadi:\n"
            "1. Telegram sozlamalari → Telegram Business → Chatbots (Chat-botlar) bo'limiga kiring (Telegram Premium kerak).\n"
            "2. Ushbu bot username'ini kiriting.\n"
            "3. Qaysi chatlarni ko'rishini tanlang va 'Javob berishga ruxsat berish'ni yoqing.\n\n"
            "🎮 Boshqaruv buyruqlari:\n"
            "/status - Bot holati va statistikasini ko'rish\n"
            "/pause - Botni vaqtincha to'xtatish\n"
            "/resume - Botni qayta ishga tushirish\n\n"
            "📢 Telegram Kanal buyruqlari:\n"
            "/channel - Kanal sozlamalari va holati\n"
            "/special - Dekabr 2026 (23:00 avto-post) 11 ta maxsus post rejasi\n"
            "/preview_special - Dekabr maxsus postini oldindan köriş (qölda)\n"
            "/queue - Har kungi 20:00 (30 kunlik) reja\n"
            "/digest_preview - Haftalik AI Dayjestni oldindan köriş (Yakşanba 21:00)\n"
            "/digest_now - Haftalik AI Dayjestni darhol kanalga çiqariş\n"
            "/repo_preview - Juma 19:00 GitHub topilmasini oldindan köriş\n"
            "/repo_now - GitHub topilmasini darhol kanalga çiqariş\n"
            "/poll_preview - Navbatdagi Quiz va sörovnomani köriş (Çor/Şan 19:00)\n"
            "/poll_results - Şanba sörovnomasi ğolibini köriş\n"
            "/quiz_now - Navbatdagi Python/AI Quizʼni kanalga çiqariş\n"
            "/poll_now - Navbatdagi Jamoa sörovnomasini kanalga çiqariş\n"
            "/export_db - SQLite bazani (.db) zaxira yuklab oliş\n"
            "/test_backup - Avtomatik zaxira (Du/Çor/Jum/Yak 23:30) sinovi\n"
            "/import_db - .db fayldan bazani tiklash\n"
            "/setchannel <@kanal> - Kanalni ulash\n"
            "/post <mavzu> - Kanalga post chiqarish\n"
            "/preview_post <mavzu> - Postni ko'rib chiqib chiqarish\n"
            "/to_ig <mavzu/matn> - Postni @jumanazarov.coder Instagram kontentiga ötkaziş\n"
            "/stats - Oxirgi 7 kunlik kanal statistikasi va obunaçi ösişi\n"
            "/setleads <on/off> - CRM xabarlarini yoqish/o'chirish\n"
            "/comments <on/off> - Izohlarga javobni yoqish/o'chirish\n\n"
            "💡 Eslatmalar:\n"
            f"- Agar chatda o'zingiz yozsangiz, bot {self._format_takeover_duration()} jim turadi.\n"
            "- Bot pul, qarz, shaxsiy ma'lumotlar va uchrashuvlarga rozi bo'lmaydi.\n"
            "- 'profile.md' faylini to'ldirishni unutmang.\n"
            "- Sinovdan o'tkazib bo'lgach, avtomatik javob berishi uchun AUTO_SEND=true qiling."
        )


def build_assistant(settings: Settings, **kwargs: Any) -> Assistant:
    """Factory function for creating an Assistant instance."""
    generator = kwargs.pop("generator", None)
    if generator is None:
        generator = make_gemini_client(settings)
    return Assistant(settings, generator, **kwargs)
