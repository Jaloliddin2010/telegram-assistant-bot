from __future__ import annotations

import math
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from dotenv import dotenv_values

MODEL_ALIASES = {
    "gemini-2.5-flash": "gemini-3.5-flash-lite",
    "gemini-2.5-pro": "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite": "gemini-3.5-flash-lite",
    "gemini-2.0-flash": "gemini-3.5-flash-lite",
    "gemini-1.5-flash": "gemini-3.5-flash-lite",
    "gemini-1.5-pro": "gemini-3.5-flash-lite",
    "gemini-3.8-flash": "gemini-3.5-flash-lite",
}

SETTING_KEYS = [
    "TELEGRAM_BOT_TOKEN",
    "OWNER_ID",
    "AUTO_SEND",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_TEMPERATURE",
    "GEMINI_TIMEOUT_SECONDS",
    "LIMIT_COOLDOWN_MINUTES",
    "OWNER_TAKEOVER_MINUTES",
    "OWNER_TAKEOVER_SECONDS",
    "DEBOUNCE_SECONDS",
    "HISTORY_LIMIT",
    "DATA_DIR",
    "DB_PATH",
    "PROFILE_PATH",
    "CHANNEL_ID",
    "DISCUSSION_CHAT_ID",
]

TRUE_VALUES = {"true", "1", "yes", "on"}
FALSE_VALUES = {"false", "0", "no", "off"}


class ConfigError(Exception):
    """Configuration error that does not leak secrets."""
    pass


@dataclass(frozen=True)
class Settings:
    owner_id: int
    bot_token: str = field(default="", repr=False)
    gemini_api_key: str = field(default="", repr=False)
    auto_send: bool = False
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_temperature: float = 0.7
    gemini_timeout_seconds: int = 60
    limit_cooldown_minutes: int = 30
    owner_takeover_minutes: float = 15.0
    owner_takeover_seconds: Optional[float] = None
    debounce_seconds: float = 1.0
    history_limit: int = 30
    data_dir: Path = field(default_factory=lambda: Path("data"))
    db_path: Optional[Path] = None
    profile_path: Path = field(default_factory=lambda: Path("profile.md"))
    channel_rules_path: Path = field(default_factory=lambda: Path("channel_rules.md"))
    channel_id: Optional[str] = None
    discussion_chat_id: Optional[str] = None
    from_environment: bool = False

    @property
    def resolved_owner_takeover_seconds(self) -> float:
        """Return effective owner takeover cooldown in seconds."""
        if self.owner_takeover_seconds is not None:
            return float(self.owner_takeover_seconds)
        return float(self.owner_takeover_minutes) * 60.0

    @property
    def resolved_db_path(self) -> Path:
        """Return explicit DB_PATH when configured, otherwise DATA_DIR/content_queue.db."""
        if self.db_path is not None:
            return self.db_path
        return self.data_dir / "content_queue.db"

    @property
    def gemini_auth_mode(self) -> str:
        if not self.gemini_api_key:
            return "no API key configured"
        if self.from_environment:
            return "API key from environment variables"
        return "API key from .env"


def _parse_bool(name: str, value: Any, default: bool, loc: str) -> bool:
    if value is None or value == "":
        return default
    val_str = str(value).strip().lower()
    if val_str in TRUE_VALUES:
        return True
    if val_str in FALSE_VALUES:
        return False
    raise ConfigError(
        f"Invalid boolean value for {name} in {loc}: '{value}'. "
        f"Use true/false, 1/0, yes/no, on/off."
    )


def _parse_int(name: str, value: Any, default: int, loc: str, min_val: Optional[int] = None) -> int:
    if value is None or value == "":
        return default
    try:
        val_int = int(str(value).strip())
    except ValueError:
        raise ConfigError(f"Invalid integer value for {name} in {loc}: '{value}'.")
    if min_val is not None and val_int < min_val:
        raise ConfigError(f"{name} in {loc} must be at least {min_val}, got {val_int}.")
    return val_int


def _parse_float(
    name: str,
    value: Any,
    default: float,
    loc: str,
    min_val: Optional[float] = None,
    *,
    exclusive_min: bool = False,
) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        val_float = float(str(value).strip())
    except ValueError:
        raise ConfigError(f"Invalid float value for {name} in {loc}: '{value}'.")
    if not math.isfinite(val_float):
        raise ConfigError(f"Invalid finite float value for {name} in {loc}: '{value}'.")
    if min_val is not None:
        if exclusive_min and val_float <= min_val:
            raise ConfigError(f"{name} in {loc} must be greater than {min_val}, got {val_float}.")
        if not exclusive_min and val_float < min_val:
            raise ConfigError(f"{name} in {loc} must be at least {min_val}, got {val_float}.")
    return val_float


def env_file_warning(path: Path) -> Optional[str]:
    """Return warning if .env is open to group/others on supported OS."""
    try:
        st = path.stat()
        if os.name != "nt":
            if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                return f"Permissions on {path} are too open ({oct(st.st_mode)[-3:]}). Run: chmod 600 {path}"
    except (OSError, ValueError):
        pass
    return None


def load_settings(
    env_file: Optional[Path | str] = None,
    *,
    require_telegram: bool = True,
    overrides: Optional[Mapping[str, Any]] = None,
    source: Optional[Mapping[str, Any]] = None,
) -> Settings:
    """
    Load settings from source dict or .env file.
    Does NOT read os.environ when source is None.
    """
    from_env = source is not None
    base_dir = Path.cwd()

    if from_env:
        raw: dict[str, Any] = dict(source or {})
        loc = "the environment variables"
    else:
        file_path = Path(env_file) if env_file else Path(".env")
        base_dir = file_path.resolve().parent
        if not file_path.exists():
            raise ConfigError(
                f"Configuration file {file_path} not found. "
                f"Run: cp .env.example .env && chmod 600 .env"
            )
        raw = dict(dotenv_values(file_path))
        loc = str(file_path)

    if overrides:
        raw.update(overrides)

    # 1. Telegram Bot Token
    bot_token = str(raw.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if require_telegram:
        if not bot_token:
            raise ConfigError(f"TELEGRAM_BOT_TOKEN is required in {loc}.")
        parts = bot_token.split(":", 1)
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1]:
            raise ConfigError(
                f"Invalid TELEGRAM_BOT_TOKEN format in {loc}. Expected <bot_id>:<token>."
            )

    # 2. Owner ID
    owner_id_raw = raw.get("OWNER_ID")
    if require_telegram:
        if owner_id_raw is None or str(owner_id_raw).strip() == "":
            raise ConfigError(f"OWNER_ID is required in {loc}.")
        try:
            owner_id = int(str(owner_id_raw).strip())
        except ValueError:
            raise ConfigError(f"OWNER_ID in {loc} must be numeric.")
    else:
        owner_id = int(str(owner_id_raw).strip()) if owner_id_raw else 0

    # 3. AUTO_SEND
    auto_send = _parse_bool("AUTO_SEND", raw.get("AUTO_SEND"), False, loc)

    # 4. Gemini API Key
    gemini_key = str(raw.get("GEMINI_API_KEY") or "").strip()
    if gemini_key and any(c.isspace() for c in gemini_key):
        raise ConfigError(f"GEMINI_API_KEY in {loc} must not contain whitespace.")

    # 5. Gemini Model & Parameters
    gemini_model_raw = str(raw.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    gemini_model = MODEL_ALIASES.get(gemini_model_raw, gemini_model_raw)
    gemini_temperature = _parse_float("GEMINI_TEMPERATURE", raw.get("GEMINI_TEMPERATURE"), 0.7, loc, 0.0)
    gemini_timeout = _parse_int("GEMINI_TIMEOUT_SECONDS", raw.get("GEMINI_TIMEOUT_SECONDS"), 60, loc, 1)
    limit_cooldown = _parse_int("LIMIT_COOLDOWN_MINUTES", raw.get("LIMIT_COOLDOWN_MINUTES"), 30, loc, 1)
    owner_takeover = _parse_float(
        "OWNER_TAKEOVER_MINUTES",
        raw.get("OWNER_TAKEOVER_MINUTES"),
        15.0,
        loc,
        0.0,
        exclusive_min=True,
    )
    owner_takeover_seconds_raw = raw.get("OWNER_TAKEOVER_SECONDS")
    if owner_takeover_seconds_raw is None or str(owner_takeover_seconds_raw).strip() == "":
        owner_takeover_seconds: Optional[float] = None
    else:
        owner_takeover_seconds = _parse_float(
            "OWNER_TAKEOVER_SECONDS",
            owner_takeover_seconds_raw,
            0.0,
            loc,
            0.0,
            exclusive_min=True,
        )
    debounce_seconds = _parse_float(
        "DEBOUNCE_SECONDS",
        raw.get("DEBOUNCE_SECONDS"),
        1.0,
        loc,
        0.0,
    )
    history_limit = _parse_int("HISTORY_LIMIT", raw.get("HISTORY_LIMIT"), 30, loc, 1)

    # 6. Paths & Channel
    data_dir_raw = raw.get("DATA_DIR")
    data_dir = Path(data_dir_raw) if data_dir_raw else base_dir / "data"

    db_path_raw = str(raw.get("DB_PATH") or "").strip()
    db_path = Path(db_path_raw) if db_path_raw else None

    profile_path_raw = raw.get("PROFILE_PATH")
    profile_path = Path(profile_path_raw) if profile_path_raw else base_dir / "profile.md"

    channel_rules_path_raw = raw.get("CHANNEL_RULES_PATH")
    channel_rules_path = Path(channel_rules_path_raw) if channel_rules_path_raw else base_dir / "channel_rules.md"

    channel_id_raw = raw.get("CHANNEL_ID")
    channel_id = str(channel_id_raw).strip() if channel_id_raw else None

    disc_raw = raw.get("DISCUSSION_CHAT_ID")
    discussion_chat_id = str(disc_raw).strip() if disc_raw else None

    return Settings(
        owner_id=owner_id,
        bot_token=bot_token,
        gemini_api_key=gemini_key,
        auto_send=auto_send,
        gemini_model=gemini_model,
        gemini_temperature=gemini_temperature,
        gemini_timeout_seconds=gemini_timeout,
        limit_cooldown_minutes=limit_cooldown,
        owner_takeover_minutes=owner_takeover,
        owner_takeover_seconds=owner_takeover_seconds,
        debounce_seconds=debounce_seconds,
        history_limit=history_limit,
        data_dir=data_dir,
        db_path=db_path,
        profile_path=profile_path,
        channel_rules_path=channel_rules_path,
        channel_id=channel_id,
        discussion_chat_id=discussion_chat_id,
        from_environment=from_env,
    )
