from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import html
import logging
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    BusinessConnection,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from assistant.db import ContentQueueDB
from assistant.html_formatter import (
    DIGEST_RECOMMENDED_MAX_CHARS,
    TELEGRAM_MESSAGE_LIMIT,
    balance_html_tags,
    escape_stray_angle_brackets,
    normalize_whitespace,
    sanitize_markdown_to_html,
    to_new_uzbek_alphabet,
    validate_and_format_html,
    validate_special_post_html,
    validate_unified_brand_post,
)
from assistant.media_sender import send_news_media_post
from assistant.news_fetcher import _normalize_url, fetch_media_news_items, prepare_real_news_post_html
from assistant.polls import format_poll_preview_html, format_poll_results_html
from assistant.scheduler import DailyChannelScheduler, build_special_hitl_keyboard
from assistant.service import Assistant
from challenge_config import CHALLENGE_DAYS
from challenge_schedule import ChallengeChannelScheduler, ChallengeStateStore

logger = logging.getLogger("assistant")

ALLOWED_UPDATES = ["message", "business_connection", "business_message", "callback_query", "channel_post", "poll"]


def parse_target_chat(chan: Any) -> int | str:
    """Parse channel identifier into integer if numeric, otherwise return string."""
    s = str(chan).strip()
    if s.startswith("-100") and s[1:].isdigit():
        return int(s)
    if s.lstrip("-").isdigit():
        return int(s)
    return s


async def send_to_channel(bot: Any, chan: Any, text: str) -> Any:
    """Send message to channel with HTML validation, disabled link preview, and plain text fallback."""
    target = parse_target_chat(chan)
    is_valid, cleaned, issues = validate_and_format_html(text)
    preview_opts = LinkPreviewOptions(is_disabled=True)
    try:
        return await bot.send_message(
            chat_id=target,
            text=cleaned,
            parse_mode="HTML",
            link_preview_options=preview_opts,
        )
    except Exception as e_html:
        logger.warning(f"HTML parse mode failed for channel post ({e_html}), retrying plain text...")
        return await bot.send_message(
            chat_id=target,
            text=text,
            link_preview_options=preview_opts,
        )


async def send_photo_to_channel(
    bot: Any,
    chan: Any,
    photo_bytes: bytes,
    caption: str,
) -> Any:
    """Send photo with caption to channel."""
    target = parse_target_chat(chan)
    photo = BufferedInputFile(photo_bytes, filename="poster.jpg")
    try:
        return await bot.send_photo(chat_id=target, photo=photo, caption=caption, parse_mode="HTML")
    except Exception as e_html:
        logger.warning(f"HTML parse mode failed for channel photo ({e_html}), retrying plain text...")
        photo2 = BufferedInputFile(photo_bytes, filename="poster.jpg")
        return await bot.send_photo(chat_id=target, photo=photo2, caption=caption)


def _format_ig_html(raw: str) -> str:
    """Sanitize Instagram output to safe Telegram HTML in New Uzbek Latin without channel footer."""
    converted = sanitize_markdown_to_html(raw or "")
    converted = to_new_uzbek_alphabet(converted, preserve_fenced_markdown=True)
    escaped = escape_stray_angle_brackets(converted)
    balanced = balance_html_tags(escaped)
    cleaned = normalize_whitespace(balanced)
    if len(cleaned) > TELEGRAM_MESSAGE_LIMIT:
        cleaned = cleaned[: TELEGRAM_MESSAGE_LIMIT - 3].rstrip() + "..."
        cleaned = balance_html_tags(cleaned)
    return cleaned


def _format_subscriber_delta(delta: int | None) -> str:
    if delta is None:
        return "birinçi snapshot saqlandi"
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return f"{delta}"
    return "0 (özgariş yöq)"


def build_start_keyboard() -> InlineKeyboardMarkup:
    """Compact owner control menu inline keyboard under /start."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👀 Keyingi postni köriş", callback_data="next_preview"),
                InlineKeyboardButton(text="🚀 Hozir kanalga çiqariş", callback_data="next_now_confirm"),
            ],
            [
                InlineKeyboardButton(text="📅 30 kunlik reja", callback_data="show_queue"),
                InlineKeyboardButton(text="📰 Dayjest preview", callback_data="digest_preview"),
            ],
            [
                InlineKeyboardButton(text="🔥 GitHub preview", callback_data="github_preview"),
                InlineKeyboardButton(text="📊 Kanal statistikasi", callback_data="show_stats"),
            ],
        ]
    )


def build_router(
    assistant: Assistant,
    scheduler: DailyChannelScheduler | None = None,
    queue_db: ContentQueueDB | None = None,
    challenge_scheduler: ChallengeChannelScheduler | None = None,
) -> Router:
    router = Router()
    owner_id = assistant.settings.owner_id
    db = queue_db or (scheduler.db if scheduler else ContentQueueDB())
    if (queue_db is not None or scheduler is not None) and assistant.db is None:
        assistant.db = db
    preview_media_seen_urls: set[str] = set()
    preview_media_last_source: str | None = None

    def _active_challenge_scheduler(bot: Any) -> ChallengeChannelScheduler:
        if challenge_scheduler is not None:
            if challenge_scheduler.bot is None:
                challenge_scheduler.bot = bot
            return challenge_scheduler
        return ChallengeChannelScheduler(
            bot=bot,
            channel_id=assistant.channel_store.channel_id or "@Jumanazarov_Coder",
            channel_resolver=lambda: assistant.channel_store.channel_id or "@Jumanazarov_Coder",
            llm_generate=assistant.generator.generate,
            state_store=ChallengeStateStore(assistant.settings.data_dir / "challenge_state.json"),
        )

    # 1. Business Connection Update
    @router.business_connection()
    async def handle_business_connection(connection: BusinessConnection) -> None:
        logger.info(
            "Received business_connection update: id=%s user_id=%s enabled=%s",
            getattr(connection, "id", None),
            getattr(getattr(connection, "user", None), "id", None),
            getattr(connection, "is_enabled", None),
        )
        assistant.on_business_connection(connection)

    # 2. Business Message Update
    @router.business_message()
    async def handle_business_message(message: Message, bot: Any) -> None:
        msg_text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
        logger.info(
            "Received business_message: conn_id=%s chat_id=%s msg_id=%s from_id=%s text_len=%d",
            getattr(message, "business_connection_id", None),
            getattr(getattr(message, "chat", None), "id", None),
            getattr(message, "message_id", None),
            getattr(getattr(message, "from_user", None), "id", None),
            len(msg_text),
        )
        await assistant.on_business_message(bot, message)

    # 3. Direct Commands from Owner
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("pause"))
    async def cmd_pause(message: Message) -> None:
        assistant.pause()
        await message.answer("⏸ Bot vaqtincha to'xtatildi (pauzada).")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("resume"))
    async def cmd_resume(message: Message) -> None:
        assistant.resume()
        await message.answer("▶️ Bot qayta ishga tushirildi va barcha taymerlar tozalandi.")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("status"))
    async def cmd_status(message: Message) -> None:
        await message.answer(assistant.status_text())

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("start"))
    async def cmd_owner_start(message: Message) -> None:
        await message.answer(
            assistant.start_text(),
            reply_markup=build_start_keyboard(),
            parse_mode="HTML",
        )

    # 4. Telegram Channel Integration Commands
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("channel"))
    async def cmd_channel_status(message: Message) -> None:
        cs = assistant.channel_store
        chan = cs.channel_id or "❌ Ulanmagan (/setchannel orqali ulang)"
        leads = "✅ Yoqilgan (DM)" if cs.notify_leads else "⏸ Öçirilgan"
        comments = "✅ Yoqilgan" if cs.reply_comments else "⏸ Öçirilgan"
        csched = _active_challenge_scheduler(None)
        cstate = csched.state_store.load()
        next_day_num = int(cstate.get("next_day", 1))
        next_day_info = (
            f"Kun #{next_day_num:02d} — {CHALLENGE_DAYS[next_day_num].topic}"
            if next_day_num in CHALLENGE_DAYS
            else "Barcha 30 kun yakunlangan"
        )
        await message.answer(
            to_new_uzbek_alphabet(
                f"📢 <b>Telegram Kanal Integratsiyasi</b>\n\n"
                f"• <b>Asosiy kanal:</b> <code>{chan}</code>\n"
                f"• <b>Mijoz murojaatlari (CRM):</b> {leads}\n"
                f"• <b>Post izohlariga avto-javob:</b> {comments}\n"
                f"• <b>Navbatdagi chellenj posti (20:00):</b> {next_day_info}\n\n"
                f"<b>30 kunlik çellenj &amp; avtomatik kontent buyruqlari:</b>\n"
                f"• <code>/next_preview</code> — Keyingi postni rasm + matn bilan köriş\n"
                f"• <code>/day_preview &lt;1..30&gt;</code> — Istalgan kun muqovasi va postini köriş\n"
                f"• <code>/next_now</code> — Keyingi postni tasdiqlab darhol kanalga çiqariş\n"
                f"• <code>/digest_preview</code> — Yakşanba 15:00 #dayjest preview\n"
                f"• <code>/github_preview</code> — Şanba 12:00 (10 000+ ⭐) GitHub topilmasi\n"
                f"• <code>/to_ig &lt;mavzu/matn&gt;</code> — @jumanazarov.coder Instagram kontenti\n"
                f"• <code>/stats</code> — Oxirgi 7 kunlik statistika va obunaçi ösişi\n"
                f"• <code>/setchannel &lt;@kanal&gt;</code> — Kanalni ulash\n"
                f"• <code>/export_db</code> / <code>/import_db</code> — SQLite baza zaxirasi"
            ),
            reply_markup=build_start_keyboard(),
            parse_mode="HTML",
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("setchannel"))
    async def cmd_set_channel(message: Message, bot: Any) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            curr = assistant.channel_store.channel_id or "Ulanmagan"
            await message.answer(
                f"📢 Hozirgi ulangan kanal: <b>{curr}</b>\n\n"
                "Kanalni ulash uchun: <code>/setchannel @kanal_nomi</code> yoki <code>/setchannel -100...</code> deb yozing.\n\n"
                "<i>Eslatma: Botni kanalingizga Admin qilib qo'shib, unga 'Post Messages' (Xabarlarni chop etish) huquqini berishni unutmang!</i>",
                parse_mode="HTML",
            )
            return

        target_channel = args[1].strip()
        try:
            target = parse_target_chat(target_channel)
            chat = await bot.get_chat(target)
            assistant.channel_store.channel_id = str(chat.id)
            title = getattr(chat, "title", target_channel)
            username = f"@{chat.username}" if getattr(chat, "username", None) else f"ID: {chat.id}"
            await message.answer(
                f"✅ <b>Kanal muvaffaqiyatli ulandi!</b>\n\n"
                f"📢 <b>Nomi:</b> {title}\n"
                f"🔗 <b>Manzil:</b> {username}\n\n"
                f"Endi <code>/post &lt;mavzu&gt;</code> yoki <code>/preview_post &lt;mavzu&gt;</code> orqali post chiqarishingiz mumkin!",
                parse_mode="HTML",
            )
        except Exception as e:
            assistant.channel_store.channel_id = target_channel
            await message.answer(
                f"⚠️ Kanal saqlandi (<code>{target_channel}</code>), lekin tekshirishda xatolik bo'ldi: {e}\n\n"
                f"Iltimos, botni kanalingizga <b>Admin</b> qilib qo'shganingizga va <b>Post Messages</b> ruxsatini berganingizga ishonch hosil qiling.\n"
                f"<i>Maslahat: Kanalingizdan bitta xabarni to'g'ridan-to'g'ri botga forward (uzatish) qilsangiz ham kanal avtomatik ulanadi!</i>",
                parse_mode="HTML",
            )

    # 4.1 Forwarded message from channel/group to connect automatically
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, F.forward_from_chat | F.forward_origin)
    async def handle_forwarded_channel_message(message: Message) -> None:
        chat_info = None
        if message.forward_from_chat and getattr(message.forward_from_chat, "type", "") in ("channel", "supergroup", "group"):
            chat_info = (
                message.forward_from_chat.id,
                getattr(message.forward_from_chat, "title", "Kanal/Guruh"),
                getattr(message.forward_from_chat, "username", None),
            )
        elif getattr(message, "forward_origin", None) and getattr(message.forward_origin, "type", "") in ("channel", "supergroup", "group", "chat"):
            origin_chat = getattr(message.forward_origin, "chat", None)
            if origin_chat:
                chat_info = (
                    origin_chat.id,
                    getattr(origin_chat, "title", "Kanal/Guruh"),
                    getattr(origin_chat, "username", None),
                )

        if not chat_info:
            return

        chat_id, title, username = chat_info
        assistant.channel_store.channel_id = str(chat_id)
        uname_str = f"@{username}" if username else f"ID: <code>{chat_id}</code>"
        await message.answer(
            f"✅ <b>Forward orqali kanal/guruh aniqlandi va ulandi!</b>\n\n"
            f"📢 <b>Nomi:</b> {title}\n"
            f"🔗 <b>Manzil:</b> {uname_str}\n\n"
            f"Endi <code>/post &lt;mavzu&gt;</code> orqali post chiqarishingiz mumkin!\n"
            f"<i>Eslatma: Bot ushbu chatda Admin va 'Post Messages' (Xabarlarni chop etish) huquqiga ega bo'lishi kerak.</i>",
            parse_mode="HTML",
        )

    # 4.2 Direct /setchannel inside the group/channel itself
    @router.message(F.chat.type.in_({"group", "supergroup"}), F.from_user.id == owner_id, Command("setchannel"))
    async def cmd_set_channel_in_group(message: Message) -> None:
        assistant.channel_store.channel_id = str(message.chat.id)
        title = message.chat.title or "Guruh/Kanal"
        await message.reply(
            f"✅ <b>Ushbu guruh/kanal muvaffaqiyatli ulandi!</b>\n\n"
            f"📢 <b>Nomi:</b> {title}\n"
            f"🆔 <b>ID:</b> <code>{message.chat.id}</code>\n\n"
            f"Endi bot bilan shaxsiy chatda <code>/post &lt;mavzu&gt;</code> deb yozsangiz, postlar to'g'ridan-to'g'ri shu yerga chiqadi!",
            parse_mode="HTML",
        )

    # 4.3 Direct /setchannel inside a channel
    @router.channel_post(Command("setchannel"))
    async def cmd_set_channel_in_channel(message: Message) -> None:
        assistant.channel_store.channel_id = str(message.chat.id)
        title = message.chat.title or "Kanal"
        try:
            await message.reply(
                f"✅ <b>Ushbu kanal muvaffaqiyatli ulandi!</b>\n\n"
                f"📢 <b>Nomi:</b> {title}\n"
                f"🆔 <b>ID:</b> <code>{message.chat.id}</code>",
                parse_mode="HTML",
            )
        except Exception:
            pass

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("setleads"))
    async def cmd_set_leads(message: Message) -> None:
        args = (message.text or "").split()
        if len(args) < 2:
            status = "yoqilgan" if assistant.channel_store.notify_leads else "o'chirilgan"
            await message.answer(
                f"Mijoz murojaatlarini kanalga yuborish (CRM) hozir: <b>{status}</b>.\n"
                f"O'zgartirish uchun: <code>/setleads on</code> yoki <code>/setleads off</code>",
                parse_mode="HTML",
            )
            return
        val = args[1].lower() in ("on", "1", "true", "ha", "yoq")
        assistant.channel_store.notify_leads = val
        state_word = "yoqildi" if val else "o'chirildi"
        await message.answer(
            f"✅ Mijoz murojaatlarini kanalga yuborish: <b>{state_word}</b>.",
            parse_mode="HTML",
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("comments"))
    async def cmd_set_comments(message: Message) -> None:
        args = (message.text or "").split()
        if len(args) < 2:
            status = "yoqilgan" if assistant.channel_store.reply_comments else "o'chirilgan"
            await message.answer(
                f"Kanal izohlariga avtomatik javob berish hozir: <b>{status}</b>.\n"
                f"O'zgartirish uchun: <code>/comments on</code> yoki <code>/comments off</code>",
                parse_mode="HTML",
            )
            return
        val = args[1].lower() in ("on", "1", "true", "ha", "yoq")
        assistant.channel_store.reply_comments = val
        state_word = "yoqildi" if val else "o'chirildi"
        await message.answer(
            f"✅ Kanal izohlariga avtomatik javob berish: <b>{state_word}</b>.",
            parse_mode="HTML",
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("post"))
    async def cmd_post(message: Message, bot: Any) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            await message.answer(
                "Iltimos, post mavzusini yozing.\n"
                "Masalan: <code>/post Sun'iy intellekt va agentlar biznesda</code>",
                parse_mode="HTML",
            )
            return

        topic = args[1].strip()
        chan = assistant.channel_store.channel_id
        if not chan:
            await message.answer(
                "⚠️ Kanal ulanmagan! Avval <code>/setchannel @kanal_nomi</code> buyrug'i orqali kanalingizni ulang.",
                parse_mode="HTML",
            )
            return

        wait_msg = await message.answer(f"⏳ <b>Gemini post tayyorlamoqda:</b> <i>{topic}</i>...", parse_mode="HTML")
        try:
            post_text = await assistant.generate_channel_post(topic)
            try:
                await send_to_channel(bot, chan, post_text)
                await wait_msg.edit_text(
                    f"✅ <b>Post muvaffaqiyatli kanalga chiqarildi!</b>\n\n{post_text}",
                    parse_mode="HTML",
                )
            except Exception as e_send:
                err_text = str(e_send)
                if "chat not found" in err_text.lower():
                    hint = "Kanal topilmadi. Bot kanalda Admin ekanligini va kanal username/ID to'g'riligini tekshiring."
                elif "rights to post" in err_text.lower() or "not enough rights" in err_text.lower():
                    hint = "Botda kanalga xabar chiqarish huquqi (Post Messages) yo'q. Kanal sozlamalaridan bot ruxsatlarini yoqing."
                else:
                    hint = f"Telegram xatoligi: {err_text}"
                await wait_msg.edit_text(
                    f"❌ <b>Post tayyorlandi, lekin kanalga yuborilmadi!</b>\n\nSabab: {hint}\n\n<i>Tayyorlangan post:</i>\n{post_text}",
                    parse_mode="HTML",
                )
        except Exception as e:
            logger.error(f"Failed to post to channel: {e}")
            await wait_msg.edit_text(f"❌ Post tayyorlashda xatolik: {e}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("image_prompt"))
    async def cmd_image_prompt(message: Message) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            await message.answer(
                "Iltimos, mavzuni yozing.\n"
                "Masalan: <code>/image_prompt PROJECT #03 AI Biznes Assistant</code>",
                parse_mode="HTML",
            )
            return
        topic = args[1].strip()
        wait_msg = await message.answer(f"⏳ <b>Gemini prompt tayyorlamoqda:</b> <i>{topic}</i>...", parse_mode="HTML")
        try:
            post_text = await assistant.generate_channel_post(topic)
            img_prompt = await assistant.generate_channel_image_prompt(topic, post_text)
            await wait_msg.delete()
            await message.answer(
                f"🎨 <b>Imagen 3 Rasm Prompti:</b>\n<code>{img_prompt}</code>\n\n"
                f"📝 <b>Post matni:</b>\n\n{post_text}",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"Failed to generate image prompt: {e}")
            await wait_msg.edit_text(f"❌ Xatolik: {e}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("post_photo"))
    async def cmd_post_photo(message: Message, bot: Any) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            await message.answer(
                "Iltimos, post mavzusini yozing.\n"
                "Masalan: <code>/post_photo PROJECT #02 Tikuvchi Yordamchisi 1/2-qism</code>",
                parse_mode="HTML",
            )
            return

        topic = args[1].strip()
        chan = assistant.channel_store.channel_id
        if not chan:
            await message.answer(
                "⚠️ Kanal ulanmagan! Avval <code>/setchannel @kanal_nomi</code> buyrug'i orqali kanalingizni ulang.",
                parse_mode="HTML",
            )
            return

        wait_msg = await message.answer(
            f"⏳ <b>Gemini post va rasm tayyorlamoqda:</b> <i>{topic}</i>...\n"
            f"<i>(1. Matn yozilmoqda → 2. AI poster chizmoqda)</i>",
            parse_mode="HTML",
        )
        try:
            post_text = await assistant.generate_channel_post(topic)
            await wait_msg.edit_text("⏳ <b>Matn tayyor! Endi rasm chizmoqda...</b>", parse_mode="HTML")
            img_prompt = await assistant.generate_channel_image_prompt(topic, post_text)
            try:
                img_bytes = await assistant.generate_channel_poster(img_prompt)
                await wait_msg.edit_text("⏳ <b>Kanalga joylanmoqda...</b>", parse_mode="HTML")
                await send_photo_to_channel(bot, chan, img_bytes, post_text)
                await wait_msg.delete()
                await message.answer_photo(
                    photo=BufferedInputFile(img_bytes, filename="preview.jpg"),
                    caption=f"✅ <b>Post va rasm kanalga muvaffaqiyatli chiqarildi!</b>\n\n{post_text}",
                    parse_mode="HTML",
                )
            except Exception as img_err:
                logger.warning(f"Image generation failed during post_photo: {img_err}")
                await wait_msg.edit_text("⏳ <b>Rasm chizilmadi, post matn ko'rinishida kanalga chiqarilmoqda...</b>", parse_mode="HTML")
                await send_to_channel(bot, chan, post_text)
                await wait_msg.delete()
                prompt_hint = f"\n\n🎨 <b>Rasm prompti:</b>\n<code>{img_prompt}</code>" if img_prompt else ""
                await message.answer(
                    f"✅ <b>Post kanalga chiqarildi (faqat matn)!</b>\n"
                    f"⚠️ <i>Rasm chizishda xatolik: {img_err}</i>\n\n"
                    f"{post_text}{prompt_hint}",
                    parse_mode="HTML",
                )
        except Exception as e:
            logger.error(f"Failed to post to channel: {e}")
            await wait_msg.edit_text(f"❌ Post chiqarishda xatolik: {e}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("preview_photo"))
    async def cmd_preview_photo(message: Message) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            await message.answer(
                "Iltimos, mavzuni yozing.\n"
                "Masalan: <code>/preview_photo PROJECT #03 AI Biznes Assistant</code>",
                parse_mode="HTML",
            )
            return

        topic = args[1].strip()
        wait_msg = await message.answer(
            f"⏳ <b>Gemini post va poster tayyorlamoqda:</b> <i>{topic}</i>...",
            parse_mode="HTML",
        )
        post_text: Optional[str] = None
        img_prompt: Optional[str] = None
        try:
            post_text = await assistant.generate_channel_post(topic)
            img_prompt = await assistant.generate_channel_image_prompt(topic, post_text)
            img_bytes = await assistant.generate_channel_poster(img_prompt)

            post_id = uuid.uuid4().hex[:8]
            posters_dir = assistant.settings.data_dir / "pending_posters"
            posters_dir.mkdir(parents=True, exist_ok=True)
            img_path = posters_dir / f"{post_id}.jpg"
            img_path.write_bytes(img_bytes)

            assistant.channel_store.add_pending_post(
                post_id=post_id,
                topic=topic,
                text=post_text,
                image_path=str(img_path),
                image_prompt=img_prompt,
            )

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✅ Kanalga chiqarish", callback_data=f"post:pub:{post_id}"),
                        InlineKeyboardButton(text="🔄 Qayta yozish", callback_data=f"post:regen:{post_id}"),
                    ],
                    [
                        InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"post:del:{post_id}"),
                    ],
                ]
            )
            await wait_msg.delete()
            await message.answer_photo(
                photo=BufferedInputFile(img_bytes, filename="preview.jpg"),
                caption=f"📝 <b>Post loyihasi (Preview):</b>\n\n{post_text}",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"Failed to preview photo post: {e}")
            if post_text:
                post_id = uuid.uuid4().hex[:8]
                assistant.channel_store.add_pending_post(
                    post_id=post_id,
                    topic=topic,
                    text=post_text,
                    image_prompt=img_prompt,
                )
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="✅ Kanalga chiqarish (Matn)", callback_data=f"post:pub:{post_id}"),
                            InlineKeyboardButton(text="🔄 Qayta yozish", callback_data=f"post:regen:{post_id}"),
                        ],
                        [
                            InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"post:del:{post_id}"),
                        ],
                    ]
                )
                await wait_msg.delete()
                prompt_hint = f"\n\n🎨 <b>Rasm uchun tayyor prompt:</b>\n<code>{img_prompt}</code>" if img_prompt else ""
                await message.answer(
                    f"⚠️ <b>Rasm generatsiya qilib bo'lmadi:</b> <i>{e}</i>\n\n"
                    f"📝 <b>Lekin post matni tayyorlandi:</b>\n\n{post_text}{prompt_hint}",
                    reply_markup=kb,
                    parse_mode="HTML",
                )
            else:
                await wait_msg.edit_text(f"❌ Rasmli post tayyorlashda xatolik: {e}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("preview_post"))
    async def cmd_preview_post(message: Message) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2:
            await message.answer(
                "Iltimos, post mavzusini yozing.\n"
                "Masalan: <code>/preview_post Dasturlashni o'rganishda 5 ta oltin qoida</code>",
                parse_mode="HTML",
            )
            return

        topic = args[1].strip()
        wait_msg = await message.answer(f"⏳ <b>Gemini post tayyorlamoqda:</b> <i>{topic}</i>...", parse_mode="HTML")
        try:
            post_text = await assistant.generate_channel_post(topic)
            post_id = uuid.uuid4().hex[:8]
            assistant.channel_store.add_pending_post(post_id, topic, post_text)

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✅ Kanalga chiqarish", callback_data=f"post:pub:{post_id}"),
                        InlineKeyboardButton(text="🔄 Qayta yozish", callback_data=f"post:regen:{post_id}"),
                    ],
                    [
                        InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"post:del:{post_id}"),
                    ],
                ]
            )
            await wait_msg.delete()
            await message.answer(
                f"📝 <b>Post loyihasi (Preview):</b>\n\n{post_text}",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"Failed to preview post: {e}")
            await wait_msg.edit_text(f"❌ Post tayyorlashda xatolik: {e}")

    # 4b. 30-Day Content Queue Commands (Daily 20:00 Asia/Tashkent)
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("queue", "reja", "jadval"))
    async def cmd_queue(message: Message) -> None:
        posts = db.get_all()
        if not posts:
            await message.answer("⚠️ Navbat bo'sh. Qayta tiklash uchun: <code>/reset_queue</code>", parse_mode="HTML")
            return

        lines = ["📅 <b>30 kunlik kontent navbati (Har kuni 20:00 da):</b>\n"]
        for p in posts:
            status = p.get("status", "pending")
            icon = "✅" if status == "published" else ("❌" if status == "failed" else "⏳")
            day = p["day_number"]
            cat = p.get("category", "")
            topic = p["topic"]
            if len(topic) > 45:
                topic = topic[:45] + "..."
            lines.append(f"{icon} <b>#{day:02d}</b> {topic} (<i>{cat}</i>)")

        lines.append("\n🎮 <b>Buyruqlar:</b>")
        lines.append("• <code>/preview_next</code> — Navbatdagi postni ko'rish")
        lines.append("• <code>/post_now</code> — Navbatdagi postni darhol kanalga chiqarish")
        lines.append("• <code>/dry_run</code> — Postni xatosizligini tekshirish (test)")
        lines.append("• <code>/post_day &lt;1-30&gt;</code> — Aniq bir kunlik postni ko'rish/chiqarish")
        lines.append("• <code>/reset_queue</code> — 30 kunlik rejani 1-kundan qayta tiklash")

        full_text = "\n".join(lines)
        if len(full_text) <= 4000:
            await message.answer(full_text, parse_mode="HTML")
        else:
            mid = 15
            part1 = ["📅 <b>30 kunlik kontent navbati (1-qism):</b>\n"]
            for p in posts[:mid]:
                icon = "✅" if p.get("status") == "published" else ("❌" if p.get("status") == "failed" else "⏳")
                top = p["topic"][:45] + "..." if len(p["topic"]) > 45 else p["topic"]
                part1.append(f"{icon} <b>#{p['day_number']:02d}</b> {top} (<i>{p.get('category', '')}</i>)")
            await message.answer("\n".join(part1), parse_mode="HTML")

            part2 = ["📅 <b>30 kunlik kontent navbati (2-qism):</b>\n"]
            for p in posts[mid:]:
                icon = "✅" if p.get("status") == "published" else ("❌" if p.get("status") == "failed" else "⏳")
                top = p["topic"][:45] + "..." if len(p["topic"]) > 45 else p["topic"]
                part2.append(f"{icon} <b>#{p['day_number']:02d}</b> {top} (<i>{p.get('category', '')}</i>)")
            part2.append("\n🎮 <b>Buyruqlar:</b>")
            part2.append("• <code>/preview_next</code> | <code>/post_now</code> | <code>/dry_run</code> | <code>/post_day &lt;N&gt;</code>")
            await message.answer("\n".join(part2), parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("preview_next"))
    async def cmd_preview_next(message: Message) -> None:
        nxt = db.get_next_pending()
        if not nxt:
            await message.answer(
                "🎉 <b>Barcha 30 ta post chiqarib bo'lingan!</b>\n"
                "Rejani qayta boshlash uchun: <code>/reset_queue</code>",
                parse_mode="HTML",
            )
            return

        day_num = nxt["day_number"]
        topic = nxt["topic"]
        is_val, final_html, issues = validate_unified_brand_post(nxt["content_html"])

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🚀 Hozir kanalga chiqarish", callback_data=f"queue:pub:{day_num}"),
                    InlineKeyboardButton(text="🔍 Dry-run tekshirish", callback_data=f"queue:dry:{day_num}"),
                ],
                [
                    InlineKeyboardButton(text="❌ Yopish", callback_data="queue:close"),
                ],
            ]
        )
        await message.answer(
            f"📝 <b>Navbatdagi post (Kun #{day_num} | 20:00 jadvali):</b>\n"
            f"📌 <b>Mavzu:</b> <i>{topic}</i>\n\n"
            f"{final_html}",
            reply_markup=kb,
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("post_now"))
    async def cmd_post_now(message: Message) -> None:
        wait_m = await message.answer("⏳ <i>Navbatdagi post tekshirilmoqda va kanalga yuborilmoqda...</i>", parse_mode="HTML")
        if not scheduler:
            await wait_m.edit_text("❌ Scheduler faollashtirilmagan.")
            return
        success, msg, post_data = await scheduler.publish_next(dry_run=False)
        await wait_m.delete()
        if success:
            await message.answer(f"🚀 {msg}", parse_mode="HTML")
        else:
            await message.answer(f"❌ {msg}", parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("dry_run"))
    async def cmd_dry_run(message: Message) -> None:
        if not scheduler:
            await message.answer("❌ Scheduler faollashtirilmagan.")
            return
        success, msg, post_data = await scheduler.publish_next(dry_run=True)
        if not success or not post_data:
            await message.answer(f"⚠️ {msg}", parse_mode="HTML")
            return

        day_num = post_data["day_number"]
        topic = post_data["topic"]
        html_out = post_data["html"]
        char_count = len(html_out)
        chan = assistant.channel_store.channel_id or "Kanal ulanmagan"

        report = (
            f"🧪 <b>DRY-RUN TEKSHIRUV HISOBOTI:</b>\n\n"
            f"• <b>Post tartibi:</b> Kun #{day_num} (30 kunlik reja)\n"
            f"• <b>Mavzu:</b> <i>{topic}</i>\n"
            f"• <b>HTML Validatsiyasi:</b> ✅ 100% toza (yagona brend uslubi + yangi alifbo)\n"
            f"• <b>Belgilar soni:</b> {char_count} ta belgi (Telegram limiti 4096)\n"
            f"• <b>Link Preview:</b> 🚫 O'chirilgan (is_disabled=True)\n"
            f"• <b>Chiqarish kanali:</b> <code>{chan}</code>\n"
            f"• <b>Rejalashtirilgan vaqt:</b> Har kuni 20:00 (Asia/Tashkent)\n\n"
            f"<b>Tayyor post ko'rinishi:</b>\n\n{html_out}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🚀 Hozir kanalga chiqarish", callback_data=f"queue:pub:{day_num}"),
                ]
            ]
        )
        await message.answer(
            report,
            reply_markup=kb,
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("post_day"))
    async def cmd_post_day(message: Message) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2 or not args[1].strip().isdigit():
            await message.answer(
                "Iltimos, kun raqamini kiriting (1 dan 30 gacha):\n"
                "Masalan: <code>/post_day 1</code>",
                parse_mode="HTML",
            )
            return

        day_num = int(args[1].strip())
        post = db.get_by_day(day_num)
        if not post:
            await message.answer(f"❌ #{day_num}-kunlik post topilmadi (1-30 oralig'ida bo'lishi kerak).", parse_mode="HTML")
            return

        status_str = "✅ Chiqarilgan" if post["status"] == "published" else ("❌ Xatolik" if post["status"] == "failed" else "⏳ Kutilmoqda")
        is_val, final_html, issues = validate_and_format_html(post["content_html"])
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🚀 Kanalga chiqarish", callback_data=f"queue:pub:{day_num}"),
                ],
                [
                    InlineKeyboardButton(text="❌ Yopish", callback_data="queue:close"),
                ],
            ]
        )
        await message.answer(
            f"📌 <b>Post #{day_num} (Holati: {status_str}):</b>\n"
            f"Mavzu: <i>{post['topic']}</i>\n\n"
            f"{final_html}",
            reply_markup=kb,
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("reset_queue"))
    async def cmd_reset_queue(message: Message) -> None:
        db.reset_queue()
        await message.answer(
            "🔄 <b>30 kunlik kontent navbati to'liq qayta tiklandi!</b>\n"
            "Barcha 30 ta post 'pending' (kutilmoqda) holatiga keltirildi va navbat 1-kundan boshlandi (Har kuni 20:00).",
            parse_mode="HTML",
        )

    # 4c. Callback query handler for queue actions
    @router.callback_query(F.data.startswith("queue:"))
    async def handle_queue_callback(callback: CallbackQuery, bot: Any) -> None:
        if not callback.from_user or callback.from_user.id != owner_id:
            await callback.answer("Ruxsat berilmagan.", show_alert=True)
            return

        data = callback.data or ""
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""

        if action == "close":
            if callback.message:
                try:
                    await callback.message.delete()
                except Exception:
                    pass
            await callback.answer("Yopildi.")
            return

        if action == "pub":
            day_num = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
            if not day_num:
                await callback.answer("Noto'g'ri post raqami.", show_alert=True)
                return

            chan = assistant.channel_store.channel_id
            if not chan:
                await callback.answer("⚠️ Kanal ulanmagan! Avval /setchannel orqali ulang.", show_alert=True)
                return

            post = db.get_by_day(day_num)
            if not post:
                await callback.answer(f"Post #{day_num} topilmadi.", show_alert=True)
                return

            is_val, final_html, issues = validate_and_format_html(post["content_html"])
            try:
                await bot.send_message(
                    chat_id=chan,
                    text=final_html,
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
                db.mark_published(day_num)
                await callback.answer("✅ Kanalga chiqarildi!")
                if callback.message:
                    try:
                        await callback.message.edit_text(
                            f"✅ <b>Post #{day_num} muvaffaqiyatli kanalga chiqarildi!</b>\n\n{final_html}",
                            parse_mode="HTML",
                            link_preview_options=LinkPreviewOptions(is_disabled=True),
                        )
                    except Exception:
                        pass
            except Exception as e:
                err = str(e)
                db.mark_failed(day_num, err)
                await callback.answer(f"❌ Xatolik: {err[:100]}", show_alert=True)

        elif action == "dry":
            day_num = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
            if not day_num:
                await callback.answer("Noto'g'ri post raqami.", show_alert=True)
                return
            post = db.get_by_day(day_num)
            if not post:
                await callback.answer("Post topilmadi.", show_alert=True)
                return
            is_val, final_html, issues = validate_and_format_html(post["content_html"])
            if is_val:
                await callback.answer(f"✅ Post #{day_num} HTML toza va tayyor ({len(final_html)} belgi).", show_alert=True)
            else:
                await callback.answer(f"⚠️ Xatoliklar: {', '.join(issues)}", show_alert=True)

    # 4d. Special December 2026 Schedule Commands (23:00 Asia/Tashkent auto-publish)
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("special", "december"))
    async def cmd_special_schedule(message: Message) -> None:
        posts = db.get_all_special_posts()
        if not posts:
            await message.answer("⚠️ Dekabr jadvali bo'sh.", parse_mode="HTML")
            return

        lines = ["📅 <b>2026-yil Dekabr Maxsus Jadvali (Soat 23:00 +05 | Avtomatik):</b>\n"]
        for p in posts:
            status = p.get("status", "pending")
            if p.get("is_sent") or status == "sent":
                icon = "✅"
            elif status == "skipped":
                icon = "⏭"
            elif status == "failed":
                icon = "❌"
            elif p.get("is_generated") or status == "awaiting_approval":
                icon = "🔔"
            else:
                icon = "⏳"

            ptype = "💻 <code>code</code>" if p["post_type"] == "code" else "📝 <code>article</code>"
            topic = p["topic"]
            if len(topic) > 52:
                topic = topic[:52] + "..."
            lines.append(f"{icon} <b>{p['target_date']}</b> [{ptype}]\n   {topic}")

        lines.append("\n🎮 <b>Buyruqlar:</b>")
        lines.append("• <code>/preview_special</code> — Navbatdagi sanani oldindan ko'rish")
        lines.append("• <code>/preview_special 2026-12-10</code> — Aniq sanani tayyorlash/ko'rish")
        lines.append("• <code>/special_dry_run 2026-12-10</code> — One-click copy kod & HTML tekshiruvi")
        lines.append("• <code>/reset_special</code> — Barcha 11 ta sanani qayta tiklash")
        await message.answer("\n".join(lines), parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("preview_special"))
    async def cmd_preview_special(message: Message, bot: Any) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) > 1 and args[1].strip():
            post = db.get_special_post_by_date(args[1].strip())
        else:
            post = db.get_next_pending_special_post()

        if not post:
            await message.answer(
                "❌ Ko'rsatilgan sana topilmadi yoki barcha 11 ta post chiqarilgan.\n"
                "Sanani tekshirish uchun: <code>/special</code>",
                parse_mode="HTML",
            )
            return

        target_date = post["target_date"]
        wait_msg = await message.answer(
            f"⏳ <b>{target_date} ({post['post_type']}) posti tayyorlanmoqda...</b>",
            parse_mode="HTML",
        )
        sched = scheduler or DailyChannelScheduler(bot, assistant, owner_id, db=db)

        if post.get("draft_html"):
            _, final_html, _ = validate_special_post_html(
                post["draft_html"], post_type=post["post_type"]
            )
            source = "draft"
        else:
            final_html, source = await sched.generate_special_draft(post, use_ai=True)
            db.save_special_post_draft(target_date, final_html, mark_generated=False)

        type_label = "Kodli post (Python)" if post["post_type"] == "code" else "Muhandislik maqolasi"
        try:
            await wait_msg.delete()
        except Exception:
            pass
        await message.answer(
            f"📝 <b>Maxsus 23:00 Post Loyihasi ({source})</b>\n"
            f"📅 <b>Sana:</b> <code>{target_date}</code> | 🏷 <b>Tur:</b> <i>{type_label}</i>\n"
            f"📌 <b>Mavzu:</b> <i>{post['topic']}</i>\n\n"
            f"{final_html}",
            reply_markup=build_special_hitl_keyboard(target_date),
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("special_dry_run"))
    async def cmd_special_dry_run(message: Message, bot: Any) -> None:
        args = (message.text or "").split(maxsplit=1)
        target_date = args[1].strip() if len(args) > 1 and args[1].strip() else None
        if not target_date:
            nxt = db.get_next_pending_special_post()
            target_date = nxt["target_date"] if nxt else "2026-12-10"

        sched = scheduler or DailyChannelScheduler(bot, assistant, owner_id, db=db)
        is_valid, msg, data = await sched.trigger_special_post(target_date=target_date, dry_run=True)
        if not data:
            await message.answer(f"⚠️ {msg}", parse_mode="HTML")
            return

        html_out = data["html"]
        has_pre_python = '<pre><code class="language-python">' in html_out
        chan = assistant.channel_store.channel_id or "Kanal ulanmagan"
        report = (
            f"🧪 <b>SPECIAL 23:00 DRY-RUN HISOBOTI:</b>\n\n"
            f"• <b>Sana:</b> <code>{data['target_date']}</code> (23:00 Asia/Tashkent)\n"
            f"• <b>Tur:</b> <code>{data['post_type']}</code>\n"
            f"• <b>Validatsiya:</b> {'✅ Toza' if is_valid else '❌ Xatolik bor'}\n"
            f"• <b>One-click Python blok:</b> {'✅ Bor' if has_pre_python else '➖ Maqola'}\n"
            f"• <b>Belgilar soni:</b> {len(html_out)} / 4096\n"
            f"• <b>Kanal:</b> <code>{chan}</code>\n\n"
            f"{html_out}"
        )
        await message.answer(
            report,
            reply_markup=build_special_hitl_keyboard(data["target_date"]),
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("reset_special"))
    async def cmd_reset_special(message: Message) -> None:
        db.reset_special_posts()
        await message.answer(
            "🔄 <b>Dekabr 2026 (23:00) maxsus jadvali qayta tiklandi!</b>\n"
            "Barcha 11 ta sana <code>pending</code> holatiga qaytarildi.",
            parse_mode="HTML",
        )

    @router.callback_query(F.data.startswith("special:"))
    async def handle_special_callback(callback: CallbackQuery, bot: Any) -> None:
        if not callback.from_user or callback.from_user.id != owner_id:
            await callback.answer("Ruxsat berilmagan.", show_alert=True)
            return

        data = callback.data or ""
        parts = data.split(":", 2)
        if len(parts) < 3:
            return

        action, target_date = parts[1], parts[2]
        sched = scheduler or DailyChannelScheduler(bot, assistant, owner_id, db=db)

        if action == "pub":
            success, msg, res_data = await sched.approve_and_publish_special_post(target_date)
            if success and res_data:
                await callback.answer("✅ Kanalga chiqarildi!")
                if callback.message:
                    try:
                        await callback.message.edit_text(
                            f"✅ <b>{target_date} posti kanalga chiqarildi!</b>\n\n{res_data['html']}",
                            parse_mode="HTML",
                            link_preview_options=LinkPreviewOptions(is_disabled=True),
                        )
                    except Exception:
                        pass
            else:
                await callback.answer(msg[:190], show_alert=True)

        elif action == "regen":
            post = db.get_special_post_by_date(target_date)
            if not post:
                await callback.answer("Sana topilmadi.", show_alert=True)
                return
            if post.get("is_sent"):
                await callback.answer("Bu post allaqachon kanalga chiqarilgan!", show_alert=True)
                return
            await callback.answer("🔄 Gemini orqali qayta yozilmoqda...")
            new_html, source = await sched.generate_special_draft(post, use_ai=True)
            db.save_special_post_draft(
                target_date,
                new_html,
                mark_generated=bool(post.get("is_generated")),
            )
            type_label = "Kodli post (Python)" if post["post_type"] == "code" else "Muhandislik maqolasi"
            if callback.message:
                try:
                    await callback.message.edit_text(
                        f"📝 <b>Qayta yozilgan loyiha ({source})</b>\n"
                        f"📅 <b>Sana:</b> <code>{target_date}</code> | 🏷 <b>Tur:</b> <i>{type_label}</i>\n"
                        f"📌 <b>Mavzu:</b> <i>{post['topic']}</i>\n\n"
                        f"{new_html}",
                        reply_markup=build_special_hitl_keyboard(target_date),
                        parse_mode="HTML",
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                    )
                except Exception as exc:
                    logger.warning(f"Failed to update regenerated special preview: {exc}")

        elif action == "skip":
            db.mark_special_post_skipped(target_date)
            if callback.message:
                try:
                    await callback.message.edit_text(
                        f"⏭ <b>{target_date} maxsus posti bekor qilindi (o‘tkazib yuborildi).</b>",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            await callback.answer("Bekor qilindi.")

    # 4e. Database Backup & Restore Commands (/export_db, /import_db) — Owner Only
    async def _process_db_import(message: Message, bot: Any, document: Any) -> None:
        raw_name = Path(getattr(document, "file_name", None) or "uploaded.db").name
        if not raw_name.lower().endswith((".db", ".sqlite", ".sqlite3")):
            await message.answer(
                "❌ <b>Noto‘g‘ri fayl turi!</b> Faqat <code>.db</code> (SQLite) faylini yuboring.",
                parse_mode="HTML",
            )
            return

        wait_msg = await message.answer("⏳ <i>SQLite baza tekshirilmoqda va tiklanmoqda...</i>", parse_mode="HTML")
        tmp_dir = Path(tempfile.mkdtemp(prefix="db_import_"))
        tmp_upload = tmp_dir / raw_name
        try:
            await bot.download(document, destination=tmp_upload)
            result = db.restore_from_backup(tmp_upload)
            stats = result["stats"]
            safety_path = result.get("safety_backup_path")
            safety_name = Path(safety_path).name if safety_path else "Mavjud emas"
            reply_html = (
                f"✅ <b>Baza muvaffaqiyatli tiklandi!</b>\n\n"
                f"📄 <b>Fayl:</b> <code>{html.escape(raw_name)}</code>\n"
                f"📊 <b>content_queue (20:00):</b> ✅ {stats['cq_published']} | ⏳ {stats['cq_pending']} | Jami: {stats['cq_total']}\n"
                f"📅 <b>scheduled_special_posts (23:00):</b> ✅ {stats['sp_sent']} | ⏳ {stats['sp_pending']} | Jami: {stats['sp_total']}\n"
                f"📰 <b>weekly_digests (Yak 21:00):</b> {stats.get('wd_published', 0)}\n"
                f"🧩 <b>channel_polls (Çor/Şan 19:00):</b> quiz {stats.get('cp_quiz', 0)} | sörovnoma {stats.get('cp_regular', 0)}\n"
                f"📦 <b>repo_spotlights (Juma 19:00):</b> {stats.get('rs_total', 0)}\n"
                f"🛡 <b>Oldingi baza zaxirasi:</b> <code>{html.escape(safety_name)}</code>"
            )
        except Exception as exc:
            err_safe = html.escape(str(exc))
            logger.warning(f"Database import failed: {exc}")
            reply_html = (
                f"❌ <b>Bazani tiklab bo‘lmadi:</b>\n<code>{err_safe}</code>\n\n"
                f"<i>Joriy baza o‘zgarishsiz qoldirildi.</i>"
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        try:
            await wait_msg.edit_text(reply_html, parse_mode="HTML")
        except Exception:
            await message.answer(reply_html, parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("export_db"))
    async def cmd_export_db(message: Message) -> None:
        tz_tashkent = timezone(timedelta(hours=5))
        now_dt = datetime.now(tz_tashkent)
        backup_name = f"backup_content_queue_{now_dt.strftime('%Y-%m-%d_%H-%M')}.db"
        tmp_dir = Path(tempfile.mkdtemp(prefix="db_export_"))
        tmp_backup = tmp_dir / backup_name

        try:
            db.create_backup(tmp_backup)
            stats = db.get_backup_stats()
            size_bytes = tmp_backup.stat().st_size
            size_kb = size_bytes / 1024.0
            caption = (
                f"💾 <b>SQLite Baza Zaxira Nusxasi</b>\n\n"
                f"🕒 <b>Vaqt:</b> <code>{now_dt.strftime('%Y-%m-%d %H:%M:%S')} (+05)</code>\n"
                f"📦 <b>Hajm:</b> <code>{size_kb:.1f} KB ({size_bytes} bayt)</code>\n\n"
                f"📊 <b>content_queue (20:00):</b>\n"
                f"• Bajarilgan: <b>{stats['cq_published']}</b> | Kutilayotgan: <b>{stats['cq_pending']}</b> | Jami: <b>{stats['cq_total']}</b>\n\n"
                f"📅 <b>scheduled_special_posts (23:00):</b>\n"
                f"• Yuborilgan: <b>{stats['sp_sent']}</b> | Kutilayotgan: <b>{stats['sp_pending']}</b> | Jami: <b>{stats['sp_total']}</b>\n\n"
                f"📰 <b>weekly_digests:</b> <b>{stats.get('wd_published', 0)}</b> | "
                f"🧩 <b>channel_polls:</b> <b>{stats.get('cp_total', 0)}</b> (quiz {stats.get('cp_quiz', 0)}, sörovnoma {stats.get('cp_regular', 0)}) | "
                f"📦 <b>repo_spotlights:</b> <b>{stats.get('rs_total', 0)}</b>\n\n"
                f"<i>Yangi VPS serverda tiklaş uçun uşbu faylni <code>/import_db</code> izohi bilan yuboring.</i>"
            )
            await message.answer_document(
                document=FSInputFile(tmp_backup, filename=backup_name),
                caption=caption,
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.error(f"Database export failed: {exc}")
            await message.answer(
                f"❌ <b>Bazani eksport qilishda xatolik:</b> <code>{html.escape(str(exc))}</code>",
                parse_mode="HTML",
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("import_db"))
    async def cmd_import_db(message: Message, bot: Any) -> None:
        doc = message.document
        if not doc and message.reply_to_message:
            doc = message.reply_to_message.document

        if not doc:
            await message.answer(
                "📥 <b>SQLite bazani tiklash:</b>\n\n"
                "1. <code>.db</code> faylni yuborib, izohiga (caption) <code>/import_db</code> deb yozing;\n"
                "2. Yoki avval <code>.db</code> faylni yuboring va unga <code>/import_db</code> deb reply qiling.",
                parse_mode="HTML",
            )
            return

        await _process_db_import(message, bot, doc)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, F.document, F.reply_to_message)
    async def handle_import_db_document_reply(message: Message, bot: Any) -> None:
        replied = message.reply_to_message
        replied_text = (replied.text or replied.caption or "").strip().lower() if replied else ""
        if "/import_db" in replied_text and message.document:
            await _process_db_import(message, bot, message.document)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("test_backup"))
    async def cmd_test_backup(message: Message, bot: Any) -> None:
        sched = scheduler or DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=owner_id, db=db)
        ok, msg, _ = await sched.run_auto_backup(manual=True)
        if not ok:
            await message.answer(f"⚠️ {msg}")

    # 4f. Weekly AI Engineering Digest & Interactive Poll/Quiz Commands — Owner Only
    def _active_scheduler(bot: Any) -> DailyChannelScheduler:
        return scheduler or DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=owner_id, db=db)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("digest_preview"))
    async def cmd_digest_preview(message: Message, bot: Any) -> None:
        await _send_digest_preview(message, bot)

    # 4f-1b. 30-Day Challenge Preview / Publish & Curated Previews — Owner Only
    async def _send_next_preview(target_msg: Message, bot: Any) -> None:
        csched = _active_challenge_scheduler(bot)
        res = await csched.preview_next_post()
        status = res.get("status")
        if status == "completed":
            await target_msg.answer(
                to_new_uzbek_alphabet("🎉 <b>Barça 30 kunlik çellenj postlari yakunlangan!</b>"),
                parse_mode="HTML",
            )
            return

        if res.get("slot_type") == "challenge":
            cover_path = Path(res["cover_path"])
            caption = res["caption"]
            await bot.send_photo(
                chat_id=target_msg.chat.id,
                photo=FSInputFile(cover_path),
                caption=caption,
                parse_mode="Markdown",
            )
            return

        await target_msg.answer(
            res["text"],
            parse_mode="Markdown",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def _send_day_preview(target_msg: Message, bot: Any, day_num: int) -> None:
        if day_num not in CHALLENGE_DAYS:
            await target_msg.answer(
                to_new_uzbek_alphabet(
                    "❌ Kun raqami <code>1..30</code> oralig'ida bölişi kerak.\n"
                    "Masalan: <code>/day_preview 1</code>"
                ),
                parse_mode="HTML",
            )
            return
        csched = _active_challenge_scheduler(bot)
        cover_path, caption = await csched.generate_challenge_post_package(day_num)
        await bot.send_photo(
            chat_id=target_msg.chat.id,
            photo=FSInputFile(cover_path),
            caption=caption,
            parse_mode="Markdown",
        )

    async def _ask_next_now_confirmation(target_msg: Message, bot: Any) -> None:
        csched = _active_challenge_scheduler(bot)
        state = csched.state_store.load()
        slot_kind = csched.get_next_slot_kind()
        if slot_kind == "challenge":
            day_num = int(state.get("next_day", 1))
            topic = CHALLENGE_DAYS[day_num].topic if day_num in CHALLENGE_DAYS else "Yakunlangan"
            label = f"20:00 Çellenj — Kun #{day_num}: {topic}"
        else:
            label = "10:00 Sara AI Yangiligi (yoki navbatdagi çellenj posti)"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Ha, kanalga çiqariş", callback_data="next_now_exec"),
                    InlineKeyboardButton(text="❌ Bekor qiliş", callback_data="next_now_cancel"),
                ]
            ]
        )
        await target_msg.answer(
            to_new_uzbek_alphabet(
                f"⚠️ <b>Rostdan ham çiqaraymi?</b>\n\n"
                f"📌 <b>Navbatdagi post:</b> {html.escape(label)}"
            ),
            reply_markup=kb,
            parse_mode="HTML",
        )

    async def _send_digest_preview(target_msg: Message, bot: Any) -> None:
        csched = _active_challenge_scheduler(bot)
        res = await csched.preview_sunday_digest()
        if res.get("status") != "ok":
            await target_msg.answer(
                to_new_uzbek_alphabet(
                    "⚠️ Oxirgi 7 kunda 5 ta sara RSS manbadan yangi #dayjest yozuvlari topilmadi."
                ),
                parse_mode="HTML",
            )
            return
        await target_msg.answer(
            res["text"],
            parse_mode="Markdown",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def _send_github_preview(target_msg: Message, bot: Any) -> None:
        csched = _active_challenge_scheduler(bot)
        res = await csched.preview_saturday_github()
        if res.get("status") != "ok":
            await target_msg.answer(
                to_new_uzbek_alphabet(
                    "⚠️ Hozirça 10 000+ star yiğgan GitHub topilmasini olib bölmadi (keyinroq urinib köring)."
                ),
                parse_mode="HTML",
            )
            return
        await target_msg.answer(
            res["text"],
            parse_mode="Markdown",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def _send_challenge_plan(target_msg: Message, bot: Any) -> None:
        csched = _active_challenge_scheduler(bot)
        next_day = int(csched.state_store.load().get("next_day", 1))
        lines = ["📅 <b>30 kunlik: Noldan AI Engineer'gaça (20:00 rejasi)</b>\n"]
        for d in sorted(CHALLENGE_DAYS):
            item = CHALLENGE_DAYS[d]
            icon = "✅" if d < next_day else ("🚀" if d == next_day else "⏳")
            rel = " [RELIZ]" if item.is_release_day else ""
            lines.append(f"{icon} <b>#{d:02d}</b> — {html.escape(item.topic)}{rel}")
        await target_msg.answer(to_new_uzbek_alphabet("\n".join(lines)), parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("next_preview"))
    async def cmd_next_preview(message: Message, bot: Any) -> None:
        await _send_next_preview(message, bot)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("day_preview"))
    async def cmd_day_preview(message: Message, bot: Any) -> None:
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip().isdigit():
            await message.answer(
                to_new_uzbek_alphabet(
                    "Iltimos, kun raqamini kiriting (1 dan 30 gaça):\n"
                    "Masalan: <code>/day_preview 1</code>"
                ),
                parse_mode="HTML",
            )
            return
        await _send_day_preview(message, bot, int(parts[1].strip()))

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("next_now"))
    async def cmd_next_now(message: Message, bot: Any) -> None:
        await _ask_next_now_confirmation(message, bot)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("github_preview"))
    async def cmd_github_preview(message: Message, bot: Any) -> None:
        await _send_github_preview(message, bot)

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("digest_now"))
    async def cmd_digest_now(message: Message, bot: Any) -> None:
        wait_msg = await message.answer(
            "⏳ <i>Haftalik AI Dayjest yiğilib kanalga çiqarilmoqda...</i>",
            parse_mode="HTML",
        )
        sched = _active_scheduler(bot)
        ok, msg, data = await sched.publish_weekly_digest(dry_run=False, use_ai=True)
        if ok and data:
            reply_text = (
                f"{msg}\n"
                f"📡 <b>Manbalar:</b> <code>{data['sources_ok']}/{data['sources_total']}</code> | "
                f"<b>Hajm:</b> <code>{data['char_count']}/{TELEGRAM_MESSAGE_LIMIT}</code>"
            )
        else:
            reply_text = f"❌ {html.escape(msg)}"
        try:
            await wait_msg.edit_text(reply_text, parse_mode="HTML")
        except Exception:
            await message.answer(reply_text, parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("poll_preview"))
    async def cmd_poll_preview(message: Message, bot: Any) -> None:
        parts = (message.text or "").split(maxsplit=1)
        filter_arg = parts[1].strip().lower() if len(parts) > 1 else ""
        sched = _active_scheduler(bot)

        types_to_show = []
        if filter_arg in ("quiz",):
            types_to_show = ["quiz"]
        elif filter_arg in ("regular", "poll", "sorovnoma"):
            types_to_show = ["regular"]
        else:
            types_to_show = ["quiz", "regular"]

        for p_type in types_to_show:
            item = sched.get_next_poll_item(p_type)
            if not item:
                label = "Quiz" if p_type == "quiz" else "Jamoa sörovnomasi"
                await message.answer(f"⚠️ {label} bankida yangi (yuborilmagan) savol qolmadi.")
            else:
                await message.answer(format_poll_preview_html(item), parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("quiz_now"))
    async def cmd_quiz_now(message: Message, bot: Any) -> None:
        sched = _active_scheduler(bot)
        ok, msg, _ = await sched.publish_next_poll("quiz")
        await message.answer(msg if ok else f"⚠️ {msg}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("poll_now"))
    async def cmd_poll_now(message: Message, bot: Any) -> None:
        sched = _active_scheduler(bot)
        ok, msg, _ = await sched.publish_next_poll("regular")
        await message.answer(msg if ok else f"⚠️ {msg}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("poll_results"))
    async def cmd_poll_results(message: Message) -> None:
        summary = db.get_poll_results_summary()
        await message.answer(format_poll_results_html(summary), parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("repo_preview"))
    async def cmd_repo_preview(message: Message, bot: Any) -> None:
        sched = _active_scheduler(bot)
        ok, msg, data = await sched.publish_next_repo_spotlight(dry_run=True, use_github_api=True)
        if not ok or not data:
            await message.answer(f"⚠️ {msg}")
            return
        await message.answer(
            f"📦 <b>Preview (kanalga yuborilmadi):</b> <code>{html.escape(data['repo_full_name'])}</code> "
            f"| <code>{data['source_mode']}</code>",
            parse_mode="HTML",
        )
        await message.answer(
            data["html"],
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("repo_now"))
    async def cmd_repo_now(message: Message, bot: Any) -> None:
        sched = _active_scheduler(bot)
        ok, msg, _ = await sched.publish_next_repo_spotlight(dry_run=False, use_github_api=True)
        await message.answer(msg if ok else f"⚠️ {msg}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("news_media"))
    async def cmd_news_media(message: Message, bot: Any) -> None:
        nonlocal preview_media_last_source
        parts = (message.text or "").split(maxsplit=1)
        arg = parts[1].strip().lower() if len(parts) > 1 else ""
        publish_to_channel = arg in ("send", "publish", "channel")

        target_chat: int | str = message.chat.id
        if publish_to_channel:
            chan = assistant.channel_store.channel_id
            if not chan:
                await message.answer("⚠️ Kanal ulanmagan! Avval /setchannel orqali ulang.")
                return
            target_chat = parse_target_chat(chan)

        wait_msg = await message.answer(
            to_new_uzbek_alphabet("⏳ <i>Haqiqiy RSS manbalardan AI yangilik va media qidirilmoqda...</i>"),
            parse_mode="HTML",
        )
        try:
            sent_urls = db.get_sent_media_news_urls() if hasattr(db, "get_sent_media_news_urls") else set()
            last_db_source = (
                db.get_last_sent_media_news_source()
                if hasattr(db, "get_last_sent_media_news_source")
                else None
            )

            if publish_to_channel:
                items = await fetch_media_news_items(
                    days=7,
                    limit=1,
                    enrich_media=True,
                    exclude_urls=sent_urls,
                    last_source_name=last_db_source,
                )
            else:
                active_exclude = sent_urls | preview_media_seen_urls
                active_last_source = preview_media_last_source or last_db_source
                items = await fetch_media_news_items(
                    days=7,
                    limit=1,
                    enrich_media=True,
                    exclude_urls=active_exclude,
                    last_source_name=active_last_source,
                )
                if not items and preview_media_seen_urls:
                    preview_media_seen_urls.clear()
                    items = await fetch_media_news_items(
                        days=7,
                        limit=1,
                        enrich_media=True,
                        exclude_urls=sent_urls,
                        last_source_name=active_last_source,
                    )

            if not items:
                await wait_msg.edit_text(
                    to_new_uzbek_alphabet("⚠️ Oxirgi 7 kunda real RSS manbalardan yangi yangilik topilmadi."),
                    parse_mode="HTML",
                )
                return

            item = items[0]
            post_html = await prepare_real_news_post_html(item, generator=getattr(assistant, "generator", None))
            sent_kind, sent_msg = await send_news_media_post(
                bot,
                target_chat,
                post_html,
                media_url=item.media_url,
                media_type=item.media_type,
                thumbnail_url=item.thumbnail_url,
                duration_seconds=item.duration_seconds,
                article_url=item.url,
            )
            norm_u = (
                db.normalize_media_news_url(item.url)
                if hasattr(db, "normalize_media_news_url")
                else _normalize_url(item.url)
            )
            if publish_to_channel:
                if hasattr(db, "record_sent_media_news"):
                    db.record_sent_media_news(
                        url=item.url,
                        title=item.title,
                        source_name=item.source_name,
                        media_type=sent_kind,
                        channel_id=str(target_chat),
                        message_id=getattr(sent_msg, "message_id", None),
                    )
                if norm_u:
                    preview_media_seen_urls.discard(norm_u)
                preview_media_last_source = item.source_name
            else:
                if norm_u:
                    preview_media_seen_urls.add(norm_u)
                preview_media_last_source = item.source_name
            dest_label = "kanalga yuborildi" if publish_to_channel else "preview yuborildi"
            await wait_msg.edit_text(
                to_new_uzbek_alphabet(
                    f"✅ <b>Real media yangilik {dest_label}</b>\n"
                    f"📡 Manba: <code>{html.escape(item.source_name)}</code> | "
                    f"Tur: <code>{sent_kind}</code>"
                ),
                parse_mode="HTML",
            )
        except Exception as exc:
            err_safe = html.escape(str(exc)[:250])
            await wait_msg.edit_text(
                to_new_uzbek_alphabet(f"❌ <b>Real media yangilik xatoligi:</b> <code>{err_safe}</code>"),
                parse_mode="HTML",
            )

    # 4f-2. Instagram Content Converter (/to_ig) & Weekly Statistics (/stats) — Owner Only
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("to_ig"))
    async def cmd_to_ig(message: Message) -> None:
        parts = (message.text or "").split(maxsplit=1)
        source_text = parts[1].strip() if len(parts) > 1 else ""
        if not source_text and message.reply_to_message:
            source_text = (
                message.reply_to_message.text
                or message.reply_to_message.caption
                or ""
            ).strip()

        if not source_text:
            await message.answer(
                to_new_uzbek_alphabet(
                    "📸 <b>Instagram kontent konverteri (@jumanazarov.coder)</b>\n\n"
                    "Foydalaniş:\n"
                    "• <code>/to_ig &lt;mavzu yoki post matni&gt;</code>\n"
                    "• Yoki mavjud postga <b>reply</b> qilib <code>/to_ig</code> yuboring."
                ),
                parse_mode="HTML",
            )
            return

        wait_msg = await message.answer(
            to_new_uzbek_alphabet("⏳ <i>@jumanazarov.coder uçun Instagram kontent tayyorlanmoqda...</i>"),
            parse_mode="HTML",
        )
        preview_opts = LinkPreviewOptions(is_disabled=True)
        try:
            raw_ig = await assistant.generate_instagram_content(source_text)
            formatted_ig = _format_ig_html(raw_ig)
            if not formatted_ig:
                raise ValueError("Gemini böş javob qaytardi.")
            try:
                await wait_msg.edit_text(
                    formatted_ig,
                    parse_mode="HTML",
                    link_preview_options=preview_opts,
                )
            except Exception as e_html:
                logger.warning(f"HTML edit failed for /to_ig ({e_html}), retrying plain text...")
                try:
                    await wait_msg.delete()
                except Exception:
                    pass
                await message.answer(
                    formatted_ig,
                    parse_mode=None,
                    link_preview_options=preview_opts,
                )
        except Exception as exc:
            err_safe = html.escape(str(exc)[:250])
            err_text = to_new_uzbek_alphabet(
                f"❌ <b>Instagram kontent yaratishda xatolik:</b> <code>{err_safe}</code>"
            )
            try:
                await wait_msg.edit_text(err_text, parse_mode="HTML")
            except Exception:
                await message.answer(err_text, parse_mode="HTML")

    async def _send_weekly_stats(target_msg: Message, bot: Any) -> None:
        stats = db.get_weekly_stats(days=7)
        chan = assistant.channel_store.channel_id
        sub_line = "Kanal ulanmagan (<code>/setchannel</code> orqali ulang)"

        if chan:
            try:
                member_count = await bot.get_chat_member_count(chat_id=parse_target_chat(chan))
                snap = db.record_subscriber_snapshot(str(chan), int(member_count))
                delta_str = _format_subscriber_delta(snap["delta"])
                if snap["previous_date"]:
                    sub_line = (
                        f"<b>{snap['subscriber_count']}</b> ta "
                        f"(<code>{delta_str}</code>, {snap['previous_date']} ga nisbatan)"
                    )
                else:
                    sub_line = f"<b>{snap['subscriber_count']}</b> ta ({delta_str})"
            except Exception as exc:
                logger.warning(f"Could not fetch subscriber count for {chan}: {exc}")
                last_snap = db.get_latest_subscriber_snapshot(str(chan))
                if last_snap:
                    sub_line = (
                        f"Hozirça olib bölmadi (oxirgi saqlangan: "
                        f"<b>{last_snap['subscriber_count']}</b> ta, {last_snap['stat_date']})"
                    )
                else:
                    sub_line = "Hozirça olib bölmadi (botda kanal ruxsatini tekşiring)"

        top_tags = stats["top_tags"]
        if top_tags:
            scope_label = "oxirgi 7 kun" if stats["top_tags_scope"] == "7d" else "umumiy"
            tags_lines = "\n".join(
                f"• <code>{html.escape(tag)}</code> — <b>{cnt}</b> marta"
                for tag, cnt in top_tags
            )
            tags_block = f"🏷 <b>Eng köp işlatilgan mavzular/teglar ({scope_label}):</b>\n{tags_lines}"
        else:
            tags_block = "🏷 <b>Eng köp işlatilgan mavzular/teglar:</b> Hozirça malumot yöq"

        report_html = to_new_uzbek_alphabet(
            f"📊 <b>Haftalik Kanal Statistikasi (oxirgi 7 kun)</b>\n\n"
            f"📝 <b>Postlar (20:00 + 23:00):</b> <b>{stats['posts_7d']}</b> ta (umumiy: <b>{stats['posts_total']}</b>)\n"
            f"• 20:00 kunlik: <code>{stats['cq_7d']}</code> / <code>{stats['cq_total']}</code>\n"
            f"• 23:00 maxsus: <code>{stats['sp_7d']}</code> / <code>{stats['sp_total']}</code>\n\n"
            f"📰 <b>AI Dayjestlar:</b> <b>{stats['digests_7d']}</b> ta (umumiy: <b>{stats['digests_total']}</b>)\n"
            f"• Saralangan yangiliklar: <code>{stats['digest_items_7d']}</code> / <code>{stats['digest_items_total']}</code>\n\n"
            f"📦 <b>GitHub topilmalari:</b> <b>{stats['rs_7d']}</b> ta (umumiy: <b>{stats['rs_total']}</b>)\n"
            f"🧩 <b>Poll / Quiz:</b> <b>{stats['cp_7d']}</b> ta (umumiy: <b>{stats['cp_total']}</b>)\n"
            f"🌐 <b>Real media yangiliklar (09:00/14:00):</b> <b>{stats.get('media_news_7d', 0)}</b> ta (umumiy: <b>{stats.get('media_news_total', 0)}</b>)\n\n"
            f"{tags_block}\n\n"
            f"👥 <b>Kanal obunaçilari:</b> {sub_line}"
        )
        await target_msg.answer(
            report_html,
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("stats"))
    async def cmd_stats(message: Message, bot: Any) -> None:
        await _send_weekly_stats(message, bot)

    # 4f-3. /start Inline Menu Callbacks — Owner Only
    @router.callback_query(
        F.data.in_({
            "next_preview",
            "next_now_confirm",
            "next_now_exec",
            "next_now_cancel",
            "show_queue",
            "digest_preview",
            "github_preview",
            "show_stats",
        })
    )
    async def handle_challenge_menu_callbacks(callback: CallbackQuery, bot: Any) -> None:
        if not callback.from_user or callback.from_user.id != owner_id:
            await callback.answer("Ruxsat berilmagan.", show_alert=True)
            return
        if not callback.message:
            await callback.answer()
            return

        action = callback.data or ""
        await callback.answer()

        if action == "next_preview":
            await _send_next_preview(callback.message, bot)
        elif action == "next_now_confirm":
            await _ask_next_now_confirmation(callback.message, bot)
        elif action == "next_now_exec":
            csched = _active_challenge_scheduler(bot)
            res = await csched.publish_next_now()
            if res.get("status") == "ok":
                detail = (
                    f"Kun #{res['day']}"
                    if res.get("slot_type") == "challenge"
                    else html.escape(str(res.get("title") or "AI yangiligi"))
                )
                msg_text = to_new_uzbek_alphabet(
                    f"✅ <b>Kanalga muvaffaqiyatli çiqarildi!</b> ({detail})"
                )
            else:
                msg_text = to_new_uzbek_alphabet(
                    "⚠️ Çiqariş uçun yangi post topilmadi yoki çellenj yakunlangan."
                )
            try:
                await callback.message.edit_text(msg_text, parse_mode="HTML")
            except Exception:
                await callback.message.answer(msg_text, parse_mode="HTML")
        elif action == "next_now_cancel":
            cancel_text = to_new_uzbek_alphabet("❌ Kanalga çiqariş bekor qilindi.")
            try:
                await callback.message.edit_text(cancel_text)
            except Exception:
                await callback.message.answer(cancel_text)
        elif action == "show_queue":
            await _send_challenge_plan(callback.message, bot)
        elif action == "digest_preview":
            await _send_digest_preview(callback.message, bot)
        elif action == "github_preview":
            await _send_github_preview(callback.message, bot)
        elif action == "show_stats":
            await _send_weekly_stats(callback.message, bot)

    # 4g. Telegram Poll Vote Tracking Update Handler
    @router.poll()
    async def handle_poll_update(poll: Any) -> None:
        poll_id = getattr(poll, "id", None)
        options = getattr(poll, "options", None) or []
        total_voters = int(getattr(poll, "total_voter_count", 0) or 0)
        if not poll_id:
            return
        votes = [int(getattr(opt, "voter_count", 0) or 0) for opt in options]
        updated = db.update_poll_votes(
            telegram_poll_id=str(poll_id),
            option_votes=votes,
            total_voters=total_voters,
        )
        if updated:
            logger.info(f"Updated poll votes for poll_id={poll_id}: votes={votes}, total={total_voters}")

    # 5. Callback query handler for post actions
    @router.callback_query(F.data.startswith("post:"))
    async def handle_post_callbacks(callback: CallbackQuery, bot: Any) -> None:
        if not callback.from_user or callback.from_user.id != owner_id:
            await callback.answer("Ruxsat berilmagan.", show_alert=True)
            return

        data = callback.data or ""
        parts = data.split(":")
        if len(parts) < 3:
            return

        action, post_id = parts[1], parts[2]
        pending = assistant.channel_store.get_pending_post(post_id)
        if not pending and action != "del":
            await callback.answer("Post muddati o'tgan yoki topilmadi.", show_alert=True)
            return

        if action == "pub":
            sched_id = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else None
            chan = assistant.channel_store.channel_id
            if not chan:
                await callback.answer("⚠️ Kanal ulanmagan! Avval /setchannel orqali ulang.", show_alert=True)
                return
            post_text = pending["text"]
            img_path_str = pending.get("image_path")
            try:
                if img_path_str and Path(img_path_str).exists():
                    img_bytes = Path(img_path_str).read_bytes()
                    await send_photo_to_channel(bot, chan, img_bytes, post_text)
                    try:
                        Path(img_path_str).unlink(missing_ok=True)
                    except OSError:
                        pass
                else:
                    await send_to_channel(bot, chan, post_text)

                assistant.channel_store.remove_pending_post(post_id)
                if sched_id:
                    assistant.schedule_store.mark_published(sched_id)

                if callback.message:
                    try:
                        await callback.message.edit_caption(
                            caption=f"✅ <b>Post muvaffaqiyatli kanalga chiqarildi!</b>\n\n{post_text}",
                            parse_mode="HTML",
                        )
                    except Exception:
                        try:
                            await callback.message.edit_text(
                                f"✅ <b>Post muvaffaqiyatli kanalga chiqarildi!</b>\n\n{post_text}",
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass
                await callback.answer("✅ Kanalga chiqarildi!")
            except Exception as e_pub:
                err_text = str(e_pub)
                if "chat not found" in err_text.lower():
                    hint = "Kanal topilmadi. Bot kanalda admin ekanligini tekshiring."
                elif "rights to post" in err_text.lower() or "not enough rights" in err_text.lower():
                    hint = "Botda kanalga post chiqarish huquqi (Post Messages) yo'q."
                else:
                    hint = f"Xatolik: {err_text[:100]}"
                await callback.answer(f"❌ {hint}", show_alert=True)

        elif action == "regen":
            topic = pending["topic"]
            await callback.answer("Qayta yozilmoqda...")
            try:
                new_text = await assistant.generate_channel_post(topic)
                img_path_str = pending.get("image_path")
                assistant.channel_store.add_pending_post(
                    post_id=post_id,
                    topic=topic,
                    text=new_text,
                    image_path=img_path_str,
                )
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="✅ Kanalga chiqarish", callback_data=f"post:pub:{post_id}"),
                            InlineKeyboardButton(text="🔄 Qayta yozish", callback_data=f"post:regen:{post_id}"),
                        ],
                        [
                            InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"post:del:{post_id}"),
                        ],
                    ]
                )
                if callback.message:
                    try:
                        await callback.message.edit_caption(
                            caption=f"📝 <b>Yangi post loyihasi (Qayta yozilgan):</b>\n\n{new_text}",
                            reply_markup=kb,
                            parse_mode="HTML",
                        )
                    except Exception:
                        await callback.message.edit_text(
                            f"📝 <b>Yangi post loyihasi (Qayta yozilgan):</b>\n\n{new_text}",
                            reply_markup=kb,
                            parse_mode="HTML",
                        )
            except Exception as e:
                await callback.answer(f"Xatolik: {e}", show_alert=True)

        elif action == "del":
            img_path_str = pending.get("image_path") if pending else None
            if img_path_str:
                try:
                    Path(img_path_str).unlink(missing_ok=True)
                except OSError:
                    pass
            assistant.channel_store.remove_pending_post(post_id)
            if callback.message:
                try:
                    await callback.message.delete()
                except Exception:
                    pass
            await callback.answer("Bekor qilindi.")

    # 6. Owner-only AI Portfolio 20 ideas commands (/ideas, /idea_now)
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("ideas"))
    async def cmd_ideas(message: Message) -> None:
        ideas = db.list_ideas()
        if not ideas:
            await message.answer("ℹ️ Portfolio ğoyalari röyxati böş.")
            return
        published_cnt = sum(1 for item in ideas if item["status"] == "published")
        pending_cnt = len(ideas) - published_cnt
        lines = [
            f"💡 <b>AI Portfolio: 20 ta ğoya</b> (Seshanba/Payshanba 18:30)",
            f"📊 Çiqarilgan: <b>{published_cnt}/{len(ideas)}</b> | Navbatda: <b>{pending_cnt}</b>\n",
        ]
        for item in ideas:
            icon = "✅" if item["status"] == "published" else "⏳"
            title_escaped = html.escape(to_new_uzbek_alphabet(str(item["title"])))
            lines.append(f"{icon} <b>#{item['num']}.</b> {title_escaped}")
        out = to_new_uzbek_alphabet("\n".join(lines))
        if len(out) > TELEGRAM_MESSAGE_LIMIT:
            out = out[: TELEGRAM_MESSAGE_LIMIT - 3].rstrip() + "..."
            out = balance_html_tags(out)
        await message.answer(out, parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("idea_now"))
    async def cmd_idea_now(message: Message, bot: Any) -> None:
        wait_msg = await message.answer("⏳ Navbatdagi AI Portfolio ğoyasi tayyorlanmoqda...")
        active_sched = scheduler or DailyChannelScheduler(bot, assistant, owner_id, db=db)
        ok, msg, _ = await active_sched.publish_next_idea(use_ai=True)
        try:
            await wait_msg.edit_text(to_new_uzbek_alphabet(msg))
        except Exception:
            await message.answer(to_new_uzbek_alphabet(msg))

    # 7. Owner reply to an escalated [[ASK_OWNER]] client question
    @router.message(
        F.chat.type == "private",
        F.from_user.id == owner_id,
        F.reply_to_message,
        F.text,
    )
    async def handle_owner_question_reply(message: Message, bot: Any) -> None:
        text = (message.text or "").strip()
        if not text or text.startswith("/"):
            return
        reply_msg = message.reply_to_message
        if not reply_msg:
            return
        reply_text = reply_msg.text or reply_msg.caption or ""
        handled, feedback = await assistant.forward_owner_answer(
            bot,
            reply_to_message_id=reply_msg.message_id,
            reply_to_text=reply_text,
            answer_text=text,
        )
        if handled and feedback:
            await message.answer(feedback)

    # 7. Channel Discussion Group Comment Replies
    @router.message(F.chat.type.in_({"group", "supergroup"}), F.from_user, ~F.from_user.is_bot)
    async def handle_discussion_comment(message: Message) -> None:
        if not assistant.channel_store.reply_comments:
            return
        if not (message.message_thread_id or message.reply_to_message):
            return
        if message.from_user and message.from_user.id == owner_id:
            return

        post_context = ""
        if message.reply_to_message:
            post_context = message.reply_to_message.text or message.reply_to_message.caption or ""

        comment_text = message.text or message.caption or ""
        if not comment_text.strip():
            return

        user_name = (message.from_user.first_name if message.from_user else "") or "Foydalanuvchi"
        try:
            reply = await assistant.generate_comment_reply(post_context, comment_text, user_name)
            if reply:
                await message.reply(reply)
        except Exception as e:
            logger.warning(f"Error replying to channel comment: {e}")

    # 7. Direct /start from Non-Owner
    @router.message(F.chat.type == "private", F.from_user.id != owner_id, Command("start"))
    async def cmd_stranger_start(message: Message) -> None:
        await message.answer(
            "Assalomu alaykum!\n\n"
            "Bu shaxsiy yordamchi bot bo'lib, faqat o'z egasi uchun xizmat qiladi. "
            "Bu yerda suhbatlashib bo'lmaydi. Iltimos, egasiga to'g'ridan-to'g'ri shaxsiy profiliga yozing."
        )

    # 8. Other messages from non-owners: silently ignore
    @router.message(F.chat.type == "private", F.from_user.id != owner_id)
    async def ignore_stranger(message: Message) -> None:
        pass

    return router
