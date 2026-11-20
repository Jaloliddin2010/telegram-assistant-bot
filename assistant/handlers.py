from __future__ import annotations

import logging
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BusinessConnection, Message

from assistant.service import Assistant

logger = logging.getLogger("assistant")

ALLOWED_UPDATES = ["message", "business_connection", "business_message"]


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

    # 4. Direct /start from Non-Owner
    @router.message(F.chat.type == "private", F.from_user.id != owner_id, Command("start"))
    async def cmd_stranger_start(message: Message) -> None:
        await message.answer(
            "Assalomu alaykum!\n\n"
            "Bu shaxsiy yordamchi bot bo'lib, faqat o'z egasi uchun xizmat qiladi. "
            "Bu yerda suhbatlashib bo'lmaydi. Iltimos, egasiga to'g'ridan-to'g'ri shaxsiy profiliga yozing."
        )

    # 5. Other messages from non-owners: silently ignore
    @router.message(F.chat.type == "private", F.from_user.id != owner_id)
    async def ignore_stranger(message: Message) -> None:
        pass

    return router
