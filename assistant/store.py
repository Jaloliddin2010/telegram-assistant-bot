from __future__ import annotations

import json
import os
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional


def ensure_private_dir(path: Path) -> Path:
    """Ensure directory exists with restricted permissions (0700)."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            path.chmod(0o700)
        except OSError:
            pass
    return path


class JsonFile:
    """Safely and atomically read/write a JSON file."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def read(self, default: Any = None) -> Any:
        if not self.path.exists():
            return default
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return default

    def write(self, data: Any) -> None:
        parent = self.path.parent
        ensure_private_dir(parent)

        # Atomic write via temporary file
        fd, tmp_path = tempfile.mkstemp(dir=parent, prefix="tmp_", suffix=".json")
        try:
            if os.name != "nt":
                os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise


class HistoryStore:
    """Maintains message history keyed by connection_id:chat_id."""

    def __init__(self, path: Path, limit: int = 30):
        self.file = JsonFile(path)
        self.limit = max(1, limit)
        self._data: dict[str, list[dict[str, Any]]] = self.file.read(default={})

    def _save(self) -> None:
        self.file.write(self._data)

    def get(self, key: str) -> list[dict[str, Any]]:
        return list(self._data.get(key, []))

    def add(
        self,
        key: str,
        *,
        role: str,
        name: str,
        text: str,
        lang: Optional[str] = None,
        ts: float,
    ) -> None:
        history = self._data.setdefault(key, [])
        history.append({
            "role": role,
            "name": name,
            "text": text,
            "lang": lang,
            "ts": ts,
        })
        if len(history) > self.limit:
            self._data[key] = history[-self.limit:]
        self._save()

    def last_language(self, key: str) -> Optional[str]:
        history = self._data.get(key, [])
        for item in reversed(history):
            if item.get("lang"):
                return item["lang"]
        return None

    def chat_count(self) -> int:
        return len(self._data)


class SeenMessages:
    """Tracks processed message keys to prevent duplicate handling."""

    def __init__(self, path: Path, capacity: int = 5000):
        self.file = JsonFile(path)
        self.capacity = max(100, capacity)
        raw = self.file.read(default=[])
        self._keys: OrderedDict[str, None] = OrderedDict()
        for k in raw:
            self._keys[k] = None

    def _save(self) -> None:
        self.file.write(list(self._keys.keys()))

    def first_time(self, key: str) -> bool:
        if key in self._keys:
            return False
        self._keys[key] = None
        while len(self._keys) > self.capacity:
            self._keys.popitem(last=False)
        self._save()
        return True


class RuntimeState:
    """Persists runtime state like pause and limit cooldowns across restarts."""

    def __init__(self, path: Path):
        self.file = JsonFile(path)
        raw = self.file.read(default={})
        self._paused: bool = bool(raw.get("paused", False))
        self._limit_until: float = float(raw.get("limit_until", 0.0))

    def _save(self) -> None:
        self.file.write({
            "paused": self._paused,
            "limit_until": self._limit_until,
        })

    @property
    def paused(self) -> bool:
        return self._paused

    @paused.setter
    def paused(self, value: bool) -> None:
        self._paused = value
        self._save()

    @property
    def limit_until(self) -> float:
        return self._limit_until

    @limit_until.setter
    def limit_until(self, value: float) -> None:
        self._limit_until = value
        self._save()


class ChannelStore:
    """Persists channel settings and pending post previews."""

    def __init__(self, path: Path):
        self.file = JsonFile(path)
        data = self.file.read(default={}) or {}
        self._channel_id: Optional[str] = data.get("channel_id")
        self._discussion_id: Optional[str] = data.get("discussion_id")
        self._leads_channel_id: Optional[str] = data.get("leads_channel_id")
        self._notify_leads: bool = data.get("notify_leads", True)
        self._reply_comments: bool = data.get("reply_comments", True)
        self._pending_posts: dict[str, dict[str, Any]] = data.get("pending_posts", {})

    def _save(self) -> None:
        self.file.write({
            "channel_id": self._channel_id,
            "discussion_id": self._discussion_id,
            "leads_channel_id": self._leads_channel_id,
            "notify_leads": self._notify_leads,
            "reply_comments": self._reply_comments,
            "pending_posts": self._pending_posts,
        })

    @property
    def channel_id(self) -> Optional[str]:
        return self._channel_id

    @channel_id.setter
    def channel_id(self, val: Optional[str]) -> None:
        self._channel_id = str(val).strip() if val else None
        self._save()

    def set_channel(self, val: Optional[str]) -> None:
        self.channel_id = val

    @property
    def discussion_id(self) -> Optional[str]:
        return self._discussion_id

    @discussion_id.setter
    def discussion_id(self, val: Optional[str]) -> None:
        self._discussion_id = str(val).strip() if val else None
        self._save()

    @property
    def leads_channel_id(self) -> Optional[str]:
        return self._leads_channel_id or self._channel_id

    @leads_channel_id.setter
    def leads_channel_id(self, val: Optional[str]) -> None:
        self._leads_channel_id = str(val).strip() if val else None
        self._save()

    @property
    def notify_leads(self) -> bool:
        return self._notify_leads

    @notify_leads.setter
    def notify_leads(self, val: bool) -> None:
        self._notify_leads = bool(val)
        self._save()

    @property
    def reply_comments(self) -> bool:
        return self._reply_comments

    @reply_comments.setter
    def reply_comments(self, val: bool) -> None:
        self._reply_comments = bool(val)
        self._save()

    def add_pending_post(
        self,
        post_id: str,
        topic: str,
        text: str,
        image_path: Optional[str] = None,
        image_prompt: Optional[str] = None,
    ) -> None:
        self._pending_posts[post_id] = {
            "topic": topic,
            "text": text,
            "image_path": image_path,
            "image_prompt": image_prompt,
        }
        if len(self._pending_posts) > 20:
            first = next(iter(self._pending_posts))
            del self._pending_posts[first]
        self._save()

    def get_pending_post(self, post_id: str) -> Optional[dict[str, Any]]:
        return self._pending_posts.get(post_id)

    def remove_pending_post(self, post_id: str) -> None:
        if post_id in self._pending_posts:
            del self._pending_posts[post_id]
            self._save()


DEFAULT_1_MONTH_SCHEDULE: list[dict[str, Any]] = [
    {
        "id": 1,
        "date_str": "27-noyabr, 23:00",
        "day": 27,
        "month": 11,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "Hozirgi AI modellari (LLM) qanday ishlaydi: prompt, kontekst oynasi va real cheklovlari.",
        "tags": ["#ai_engineering", "#python"],
        "published": False,
        "notified": False,
    },
    {
        "id": 2,
        "date_str": "29-noyabr, 23:00",
        "day": 29,
        "month": 11,
        "hour": 23,
        "minute": 0,
        "category": "#backend_notes #build_in_public",
        "topic": "Localhost dan Productionga chiqishda eng ko‘p uchraydigan 3 ta xato va ularning oldini olish.",
        "tags": ["#backend_notes", "#build_in_public", "#python"],
        "published": False,
        "notified": False,
    },
    {
        "id": 3,
        "date_str": "1-dekabr, 23:00",
        "day": 1,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "RAG nima va nima uchun biznes hujjatlarida AI \"to‘qib chiqarish\" (hallucination)ni kamaytiradi?",
        "tags": ["#ai_engineering", "#python"],
        "published": False,
        "notified": False,
    },
    {
        "id": 4,
        "date_str": "3-dekabr, 23:00",
        "day": 3,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#pc_fix #backend_notes",
        "topic": "Kompyuter va ish muhitida band port yoki osilgan Python jarayonini 10 soniyada to‘xtatish.",
        "tags": ["#pc_fix", "#backend_notes", "#python"],
        "published": False,
        "notified": False,
    },
    {
        "id": 5,
        "date_str": "5-dekabr, 23:00",
        "day": 5,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "Hozirgi AI trendlari: oddiy chatbot bilan haqiqiy AI Agent o‘rtasidagi amaliy farq.",
        "tags": ["#ai_engineering", "#build_in_public"],
        "published": False,
        "notified": False,
    },
    {
        "id": 6,
        "date_str": "7-dekabr, 23:00",
        "day": 7,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#build_in_public",
        "topic": "Nega ko‘p loyihalar g‘oyada qolib ketadi? Real foydalanuvchiga mahsulot topshirish tajribasi.",
        "tags": ["#build_in_public", "#backend_notes"],
        "published": False,
        "notified": False,
    },
    {
        "id": 7,
        "date_str": "9-dekabr, 23:00",
        "day": 9,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "RAG tizimida javob aniqligini oshirish: hujjatlarni bo‘lish (chunking) va qidiruv mantiqi.",
        "tags": ["#ai_engineering", "#python"],
        "published": False,
        "notified": False,
    },
    {
        "id": 8,
        "date_str": "11-dekabr, 23:00",
        "day": 11,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#backend_notes",
        "topic": "SQLite ma’lumotlar bazasini tartibli yuritish: zaxira nusxa (backup) va xavfsiz o‘zgarishlar.",
        "tags": ["#backend_notes", "#python"],
        "published": False,
        "notified": False,
    },
    {
        "id": 9,
        "date_str": "13-dekabr, 23:00",
        "day": 13,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "Hozirgi kundagi AI vositalaridan (LLM API, kodlash va avtomatlashtirish) muhandis qanday foydalanadi?",
        "tags": ["#ai_engineering", "#tech_news"],
        "published": False,
        "notified": False,
    },
    {
        "id": 10,
        "date_str": "15-dekabr, 23:00",
        "day": 15,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "AI Agent qachon foydali, qachon esa oddiy if/else yoki Python skript aniqroq?",
        "tags": ["#ai_engineering", "#backend_notes"],
        "published": False,
        "notified": False,
    },
    {
        "id": 11,
        "date_str": "17-dekabr, 23:00",
        "day": 17,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#backend_notes",
        "topic": "BOT_TOKEN, ADMIN_ID va API kalitlarni kodga yozmasdan muhit o‘zgaruvchilari (env) bilan boshqarish.",
        "tags": ["#backend_notes", "#python", "#pc_fix"],
        "published": False,
        "notified": False,
    },
    {
        "id": 12,
        "date_str": "19-dekabr, 23:00",
        "day": 19,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "Biznes uchun AI tizimda \"bilmayman\" deyish va murakkab savolni operatorga uzatish mantiqi.",
        "tags": ["#ai_engineering", "#case_study"],
        "published": False,
        "notified": False,
    },
    {
        "id": 13,
        "date_str": "21-dekabr, 23:00",
        "day": 21,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#build_in_public",
        "topic": "Loglarni o‘qish odati: xatoni taxmin qilish o‘rniga serverdagi aniq sababni topish.",
        "tags": ["#build_in_public", "#pc_fix", "#backend_notes"],
        "published": False,
        "notified": False,
    },
    {
        "id": 14,
        "date_str": "23-dekabr, 23:00",
        "day": 23,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering",
        "topic": "Hozirgi AI modellarida kontekst, tezlik va tannarx (token / narx) muvozanatini ushlash.",
        "tags": ["#ai_engineering", "#tech_news"],
        "published": False,
        "notified": False,
    },
    {
        "id": 15,
        "date_str": "25-dekabr, 23:00",
        "day": 25,
        "month": 12,
        "hour": 23,
        "minute": 0,
        "category": "#ai_engineering #backend_notes",
        "topic": "24/7 ishlaydigan AI va bot tizimlarida xavfsizlik, nazorat va barqarorlik qoidalari.",
        "tags": ["#ai_engineering", "#backend_notes", "#python"],
        "published": False,
        "notified": False,
    },
]


class ScheduleStore:
    """Manages the 1-month content plan schedule and publication status."""

    def __init__(self, path: Path):
        self.file = JsonFile(path)
        loaded = self.file.read(default=None)
        if loaded is None or not isinstance(loaded, list) or len(loaded) == 0:
            self._items: list[dict[str, Any]] = [dict(item) for item in DEFAULT_1_MONTH_SCHEDULE]
            self._save()
        else:
            self._items = loaded

    def _save(self) -> None:
        self.file.write(self._items)

    def get_all(self) -> list[dict[str, Any]]:
        return list(self._items)

    def get_by_id(self, post_id: int) -> Optional[dict[str, Any]]:
        for item in self._items:
            if item.get("id") == post_id:
                return item
        return None

    def get_next_pending(self) -> Optional[dict[str, Any]]:
        for item in self._items:
            if not item.get("published", False):
                return item
        return None

    def mark_published(self, post_id: int) -> None:
        for item in self._items:
            if item.get("id") == post_id:
                item["published"] = True
                self._save()
                return

    def mark_notified(self, post_id: int) -> None:
        for item in self._items:
            if item.get("id") == post_id:
                item["notified"] = True
                self._save()
                return

    def reset_schedule(self) -> None:
        self._items = [dict(item) for item in DEFAULT_1_MONTH_SCHEDULE]
        self._save()
