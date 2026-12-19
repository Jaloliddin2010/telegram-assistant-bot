from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Coroutine, Dict, List, Optional

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetBusinessConnection, SendMessage, TelegramMethod
from aiogram.methods.base import Response
from aiogram.types import (
    BusinessConnection,
    Chat,
    Message,
    MessageEntity,
    Update,
    User,
)

from assistant.config import Settings
from assistant.handlers import build_router
from assistant.service import Assistant, Outcome


class Clock:
    def __init__(self, start: float = 1700000000.0):
        self.time = start

    def __call__(self) -> float:
        return self.time

    def advance(self, seconds: float) -> None:
        self.time += seconds


class FakeGenerator:
    def __init__(self, responses: Optional[List[Any]] = None):
        self.responses = list(responses or [])
        self.calls: List[Dict[str, str]] = []
        self.hook: Optional[Callable[[], Coroutine[Any, Any, None]]] = None

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append({"system": system_prompt, "user": user_prompt})
        if self.hook:
            await self.hook()
        if not self.responses:
            return "Mock reply from Gemini."
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return str(item)

    async def inspect(self) -> Dict[str, Any]:
        return {
            "auth": "fake-auth",
            "model": "fake-model",
            "reply": "OK",
            "status": "healthy",
        }


class RecordingSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.requests: List[TelegramMethod[Any]] = []
        self.connections: Dict[str, BusinessConnection] = {}
        self.next_message_id: int = 1000

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: Optional[int] = None,
    ) -> Any:
        self.requests.append(method)

        if isinstance(method, GetBusinessConnection):
            conn_id = method.business_connection_id
            if conn_id in self.connections:
                return self.connections[conn_id]
            raise TelegramBadRequest(
                method=method,
                message=f"Business connection {conn_id} not found",
            )

        if isinstance(method, SendMessage):
            self.next_message_id += 1
            chat = Chat(id=method.chat_id, type="private")
            now = datetime.now()
            return Message(
                message_id=self.next_message_id,
                date=now,
                chat=chat,
                text=method.text,
                business_connection_id=method.business_connection_id,
            )

        return True

    async def stream_content(
        self,
        url: str,
        headers: Optional[Dict[str, Any]] = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        raise AssertionError("stream_content should not be called in tests")
        yield b""

    async def close(self) -> None:
        pass


class Harness:
    def __init__(
        self,
        tmp_path: Path,
        *,
        owner_id: int = 123456,
        auto_send: bool = False,
        responses: Optional[List[Any]] = None,
        overrides: Optional[Dict[str, Any]] = None,
    ):
        self.tmp_path = tmp_path
        self.owner_id = owner_id
        self.clock = Clock()
        self.generator = FakeGenerator(responses)
        self.session = RecordingSession()

        self.data_dir = tmp_path / "data"
        self.profile_path = tmp_path / "profile.md"
        self.profile_path.write_text(
            "# Men haqimda\nIsmim Alisher, dasturchiman.\n", encoding="utf-8"
        )

        cfg: Dict[str, Any] = {
            "owner_id": owner_id,
            "bot_token": "123456789:ABCdefGHIjklMNOpqrsTUVwxyz",
            "gemini_api_key": "fake_gemini_api_key",
            "auto_send": auto_send,
            "data_dir": self.data_dir,
            "profile_path": self.profile_path,
        }
        if overrides:
            cfg.update(overrides)

        self.settings = Settings(**cfg)
        self.bot = Bot(token=self.settings.bot_token, session=self.session)
        self.dp = Dispatcher()
        self.previews: List[Any] = []

        self.assistant = Assistant(
            self.settings,
            self.generator,
            clock=self.clock,
            preview_sink=lambda p: self.previews.append(p),
        )
        self.router = build_router(self.assistant)
        self.dp.include_router(self.router)

    def restart(self) -> None:
        """Create new Assistant with same data dir to test restart persistence."""
        self.assistant = Assistant(
            self.settings,
            self.generator,
            clock=self.clock,
            preview_sink=lambda p: self.previews.append(p),
        )
        self.dp = Dispatcher()
        self.router = build_router(self.assistant)
        self.dp.include_router(self.router)

    def set_connection(
        self,
        connection_id: str = "conn_1",
        *,
        user_id: Optional[int] = None,
        is_enabled: bool = True,
        can_reply: bool = True,
    ) -> BusinessConnection:
        user = User(
            id=user_id if user_id is not None else self.owner_id,
            is_bot=False,
            first_name="Owner",
        )
        raw_payload = {
            "id": connection_id,
            "user": user.model_dump(),
            "user_chat_id": user.id,
            "date": 1700000000,
            "can_reply": can_reply,
            "is_enabled": is_enabled,
            "rights": {"can_reply": can_reply},
        }
        conn = BusinessConnection.model_validate(raw_payload)
        self.session.connections[connection_id] = conn
        return conn

    async def feed_connection_update(self, conn: BusinessConnection) -> None:
        update = Update(
            update_id=1,
            business_connection=conn,
        )
        await self.dp.feed_update(self.bot, update)

    async def feed_business_message(
        self,
        text: str,
        *,
        from_id: int = 999999,
        from_name: str = "Friend",
        is_bot: bool = False,
        chat_id: int = 888888,
        message_id: int = 1,
        connection_id: str = "conn_1",
        via_business_bot: bool = False,
        extra_fields: Optional[Dict[str, Any]] = None,
        wait_for_debounce: bool = True,
    ) -> Outcome:
        user = User(id=from_id, is_bot=is_bot, first_name=from_name)
        chat = Chat(id=chat_id, type="private", first_name=from_name)

        payload: Dict[str, Any] = {
            "message_id": message_id,
            "date": int(self.clock()),
            "chat": chat.model_dump(),
            "from": user.model_dump(),
            "text": text,
            "business_connection_id": connection_id,
        }
        if via_business_bot:
            payload["sender_business_bot"] = User(id=111, is_bot=True, first_name="Bot").model_dump()
        if extra_fields:
            payload.update(extra_fields)

        message = Message.model_validate(payload)
        update = Update(update_id=message_id, business_message=message)
        await self.dp.feed_update(self.bot, update)
        if wait_for_debounce:
            await self.assistant.await_pending_debounces()
        return self.assistant.outcomes[-1] if self.assistant.outcomes else Outcome.error

    async def feed_direct_message(
        self,
        text: str,
        *,
        from_id: Optional[int] = None,
        is_command: bool = False,
    ) -> None:
        uid = from_id if from_id is not None else self.owner_id
        user = User(id=uid, is_bot=False, first_name="User")
        chat = Chat(id=uid, type="private")

        entities = []
        if is_command or text.startswith("/"):
            cmd_len = len(text.split()[0])
            entities.append(MessageEntity(type="bot_command", offset=0, length=cmd_len))

        msg = Message(
            message_id=999,
            date=datetime.now(),
            chat=chat,
            from_user=user,
            text=text,
            entities=entities,
        )
        update = Update(update_id=999, message=msg)
        await self.dp.feed_update(self.bot, update)


@pytest.fixture
def make_harness(tmp_path: Path) -> Callable[..., Harness]:
    def _create(**kwargs: Any) -> Harness:
        return Harness(tmp_path, **kwargs)

    return _create
