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
