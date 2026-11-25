from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import uuid
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    BusinessConnection,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from assistant.service import Assistant

logger = logging.getLogger("assistant")

ALLOWED_UPDATES = ["message", "business_connection", "business_message", "callback_query", "channel_post"]


def parse_target_chat(chan: Any) -> int | str:
    """Parse channel identifier into integer if numeric, otherwise return string."""
    s = str(chan).strip()
    if s.startswith("-100") and s[1:].isdigit():
        return int(s)
    if s.lstrip("-").isdigit():
        return int(s)
    return s


async def send_to_channel(bot: Any, chan: Any, text: str) -> Any:
    """Send message to channel with HTML and plain text fallback."""
    target = parse_target_chat(chan)
    try:
        return await bot.send_message(chat_id=target, text=text, parse_mode="HTML")
    except Exception as e_html:
        logger.warning(f"HTML parse mode failed for channel post ({e_html}), retrying plain text...")
        return await bot.send_message(chat_id=target, text=text)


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


def build_router(assistant: Assistant) -> Router:
    router = Router()
    owner_id = assistant.settings.owner_id

    # 1. Business Connection Update
    @router.business_connection()
    async def handle_business_connection(connection: BusinessConnection) -> None:
        assistant.on_business_connection(connection)

    # 2. Business Message Update
    @router.business_message()
    async def handle_business_message(message: Message, bot: Any) -> None:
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
        await message.answer(assistant.start_text())

    # 4. Telegram Channel Integration Commands
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("channel"))
    async def cmd_channel_status(message: Message) -> None:
        cs = assistant.channel_store
        chan = cs.channel_id or "❌ Ulanmagan (/setchannel orqali ulang)"
        leads = "✅ Yoqilgan" if cs.notify_leads else "⏸ O'chirilgan"
        comments = "✅ Yoqilgan" if cs.reply_comments else "⏸ O'chirilgan"
        leads_ch = cs.leads_channel_id or "Asosiy kanal"
        await message.answer(
            f"📢 <b>Telegram Kanal Integratsiyasi</b>\n\n"
            f"• <b>Asosiy kanal:</b> <code>{chan}</code>\n"
            f"• <b>Mijoz murojaatlarini kanalga yuborish (CRM):</b> {leads} ({leads_ch})\n"
            f"• <b>Post izohlariga avtomatik javob berish:</b> {comments}\n\n"
            f"<b>Buyruqlar:</b>\n"
            f"• <code>/post &lt;mavzu&gt;</code> — Matnli post chiqarish\n"
            f"• <code>/post_photo &lt;mavzu&gt;</code> — Rasm (Imagen 3) bilan to'g'ridan-to'g'ri chiqarish\n"
            f"• <code>/preview_photo &lt;mavzu&gt;</code> — Rasm va postni ko'rib chiqib chiqarish\n"
            f"• <code>/preview_post &lt;mavzu&gt;</code> — Matnli postni ko'rib chiqib chiqarish\n"
            f"• <code>/image_prompt &lt;mavzu&gt;</code> — Imagen 3 rasm promptini ko'rish\n"
            f"• <code>/setchannel &lt;@kanal&gt;</code> — Kanalingizni ulash\n"
            f"• <code>/setleads &lt;on/off&gt;</code> — CRM bildirishnomalarini yoqish/o'chirish\n"
            f"• <code>/comments &lt;on/off&gt;</code> — Izohlarga avto-javobni yoqish/o'chirish",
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

    # 4b. 1-Month Schedule Commands
    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("schedule", "reja"))
    async def cmd_schedule(message: Message) -> None:
        items = assistant.schedule_store.get_all()
        lines = ["📅 <b>1 Oylik Matnli Kontent Rejasi (23:00 +05):</b>\n"]
        for it in items:
            status_icon = "✅" if it.get("published") else ("🔔" if it.get("notified") else "⏳")
            lines.append(f"{it['id']}. {status_icon} <b>{it['date_str']}</b> | <i>{it['category']}</i>\n   {it['topic']}")
        lines.append("\n🎮 <b>Buyruqlar:</b>")
        lines.append("• <code>/next_post</code> — Rejadagi navbatdagi postni tayyorlash")
        lines.append("• <code>/post_num &lt;1-15&gt;</code> — Istalgan raqamli postni tayyorlash")
        lines.append("• <code>/reja_reset</code> — Barcha postlarni qayta tiklash")
        await message.answer("\n".join(lines), parse_mode="HTML")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("next_post"))
    async def cmd_next_post(message: Message) -> None:
        next_item = assistant.schedule_store.get_next_pending()
        if not next_item:
            await message.answer(
                "🎉 <b>Barcha 15 ta rejadagi postlar chiqarib bo'lingan!</b>\n"
                "Rejani qaytadan boshlash uchun: <code>/reja_reset</code>",
                parse_mode="HTML",
            )
            return

        topic = next_item["topic"]
        wait_msg = await message.answer(
            f"⏳ <b>Gemini {next_item['id']}-postni tayyorlamoqda ({next_item['date_str']}):</b>\n<i>{topic}</i>...",
            parse_mode="HTML",
        )
        try:
            post_text = await assistant.generate_channel_post(topic)
            post_id = uuid.uuid4().hex[:8]
            assistant.channel_store.add_pending_post(post_id, topic, post_text)

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="✅ Kanalga chiqarish",
                            callback_data=f"post:pub:{post_id}:{next_item['id']}",
                        ),
                        InlineKeyboardButton(text="🔄 Qayta yozish", callback_data=f"post:regen:{post_id}"),
                    ],
                    [
                        InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"post:del:{post_id}"),
                    ],
                ]
            )
            await wait_msg.delete()
            await message.answer(
                f"📝 <b>Post loyihasi ({next_item['id']}-post | {next_item['date_str']}):</b>\n\n{post_text}",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"Failed to generate scheduled post: {e}")
            await wait_msg.edit_text(f"❌ Post tayyorlashda xatolik: {e}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("post_num"))
    async def cmd_post_num(message: Message) -> None:
        args = (message.text or "").split(maxsplit=1)
        if len(args) < 2 or not args[1].strip().isdigit():
            await message.answer(
                "Iltimos, post raqamini kiriting (1 dan 15 gacha).\nMasalan: <code>/post_num 1</code>",
                parse_mode="HTML",
            )
            return
        p_id = int(args[1].strip())
        item = assistant.schedule_store.get_by_id(p_id)
        if not item:
            await message.answer("Bunday raqamli post topilmadi (1 dan 15 gacha tanlang).", parse_mode="HTML")
            return

        topic = item["topic"]
        wait_msg = await message.answer(
            f"⏳ <b>Gemini {item['id']}-postni tayyorlamoqda ({item['date_str']}):</b>\n<i>{topic}</i>...",
            parse_mode="HTML",
        )
        try:
            post_text = await assistant.generate_channel_post(topic)
            post_id = uuid.uuid4().hex[:8]
            assistant.channel_store.add_pending_post(post_id, topic, post_text)

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="✅ Kanalga chiqarish",
                            callback_data=f"post:pub:{post_id}:{item['id']}",
                        ),
                        InlineKeyboardButton(text="🔄 Qayta yozish", callback_data=f"post:regen:{post_id}"),
                    ],
                    [
                        InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"post:del:{post_id}"),
                    ],
                ]
            )
            await wait_msg.delete()
            await message.answer(
                f"📝 <b>Post loyihasi ({item['id']}-post | {item['date_str']}):</b>\n\n{post_text}",
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error(f"Failed to generate post_num: {e}")
            await wait_msg.edit_text(f"❌ Post tayyorlashda xatolik: {e}")

    @router.message(F.chat.type == "private", F.from_user.id == owner_id, Command("reja_reset"))
    async def cmd_reja_reset(message: Message) -> None:
        assistant.schedule_store.reset_schedule()
        await message.answer(
            "🔄 <b>1 Oylik reja muvaffaqiyatli qayta tiklandi!</b>\n"
            "Barcha 15 ta post 'kutilmoqda' holatiga o'tkazildi.",
            parse_mode="HTML",
        )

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

    # 6. Channel Discussion Group Comment Replies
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


async def run_content_scheduler(bot: Any, assistant: Any, owner_id: int) -> None:
    """Background task checking 1-month plan at 23:00 (+05:00) every 2 days."""
    tz_tashkent = timezone(timedelta(hours=5))
    logger.info("Content scheduler background task started (Tashkent +05:00, checking every 45s).")
    while True:
        try:
            now = datetime.now(tz_tashkent)
            # Trigger window: 23:00 to 23:05
            if now.hour == 23 and now.minute <= 5:
                for item in assistant.schedule_store.get_all():
                    if not item.get("notified") and not item.get("published"):
                        if item.get("day") == now.day and item.get("month") == now.month:
                            assistant.schedule_store.mark_notified(item["id"])
                            topic = item["topic"]
                            post_text = await assistant.generate_channel_post(topic)
                            post_id = uuid.uuid4().hex[:8]
                            assistant.channel_store.add_pending_post(
                                post_id=post_id,
                                topic=topic,
                                text=post_text,
                            )
                            kb = InlineKeyboardMarkup(
                                inline_keyboard=[
                                    [
                                        InlineKeyboardButton(
                                            text="✅ Kanalga chiqarish",
                                            callback_data=f"post:pub:{post_id}:{item['id']}",
                                        ),
                                        InlineKeyboardButton(
                                            text="🔄 Qayta yozish",
                                            callback_data=f"post:regen:{post_id}",
                                        ),
                                    ],
                                    [
                                        InlineKeyboardButton(
                                            text="❌ Bekor qilish",
                                            callback_data=f"post:del:{post_id}",
                                        ),
                                    ],
                                ]
                            )
                            await bot.send_message(
                                chat_id=owner_id,
                                text=(
                                    f"🔔 <b>Soat 23:00 bo'ldi! Rejadagi navbatdagi post tayyor:</b>\n"
                                    f"📌 <b>{item['id']}-post ({item['date_str']})</b>\n\n"
                                    f"{post_text}"
                                ),
                                reply_markup=kb,
                                parse_mode="HTML",
                            )
        except Exception as e:
            logger.error(f"Error in content scheduler loop: {e}")
        await asyncio.sleep(45)
