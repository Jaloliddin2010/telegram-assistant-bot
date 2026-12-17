"""Centralized, secret-safe Admin Alert manager with per-type cooldown."""

from __future__ import annotations

import html
import logging
import re
import time
from typing import Any, Callable, Iterable, Optional

from assistant.gemini_client import GeminiLimitError, GeminiTimeout, redact_text

logger = logging.getLogger("alerts")

DEFAULT_ALERT_COOLDOWN_SECONDS = 3600  # 60 minutes per alert type
MAX_ALERT_DETAIL_LEN = 220

_SECRET_PATTERNS = (
    (re.compile(r"AIza[0-9A-Za-z_\-]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{20,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|key|token|access_token)=)[^&\s]+"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)((?:gemini_api_key|telegram_bot_token|api[_-]?key|bot_token|secret)\s*[:=]\s*)"
            r"['\"]?[^\s,'\"]+['\"]?"
        ),
        r"\1[REDACTED]",
    ),
)


def sanitize_alert_text(
    text: str,
    *,
    secrets: Iterable[str] = (),
    max_len: int = MAX_ALERT_DETAIL_LEN,
) -> str:
    """Strip API keys, tokens, and secrets and cap message length for safe admin alerts."""
    cleaned = str(text or "").strip()
    for secret in secrets:
        if secret and len(secret) >= 4:
            cleaned = redact_text(cleaned, secret)
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def classify_gemini_alert_type(exc: BaseException) -> Optional[str]:
    """Return alert type key for Gemini quota/rate-limit or timeout failures, else None."""
    if isinstance(exc, GeminiLimitError):
        return "gemini_limit"
    if isinstance(exc, (GeminiTimeout, TimeoutError)):
        return "gemini_timeout"
    msg = str(exc).lower()
    if any(
        token in msg
        for token in (
            "429",
            "resource_exhausted",
            "resource exhausted",
            "quota",
            "rate limit",
            "rate_limit",
            "too many requests",
        )
    ):
        return "gemini_limit"
    if any(token in msg for token in ("timeout", "timed out", "deadline exceeded")):
        return "gemini_timeout"
    return None


class AdminAlertManager:
    """Sends concise, secret-redacted alerts to ADMIN_ID with per-type cooldown."""

    def __init__(
        self,
        owner_id: int,
        *,
        cooldown_seconds: int = DEFAULT_ALERT_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.time,
        secrets: Iterable[str] = (),
    ):
        self.owner_id = owner_id
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self._secrets = tuple(s for s in secrets if s and len(s) >= 4)
        self._last_sent: dict[str, float] = {}

    def can_send(self, alert_type: str) -> bool:
        """Return True if alert_type is outside its cooldown window."""
        now = self.clock()
        last = self._last_sent.get(alert_type)
        return last is None or (now - last) >= self.cooldown_seconds

    async def send_alert(
        self,
        bot: Any,
        alert_type: str,
        title: str,
        detail: str = "",
    ) -> bool:
        """Send an HTML alert to ADMIN_ID if not suppressed by cooldown."""
        if not bot or not self.owner_id:
            return False
        if not self.can_send(alert_type):
            logger.info(f"Admin alert suppressed by cooldown ({self.cooldown_seconds}s): {alert_type}")
            return False

        safe_title = html.escape(sanitize_alert_text(title, secrets=self._secrets, max_len=120))
        safe_detail = html.escape(
            sanitize_alert_text(detail, secrets=self._secrets, max_len=MAX_ALERT_DETAIL_LEN)
        )
        text = f"⚠️ <b>Admin ogohlantiriş</b>\n{safe_title}"
        if safe_detail:
            text += f"\n<code>{safe_detail}</code>"

        self._last_sent[alert_type] = self.clock()
        try:
            await bot.send_message(
                chat_id=self.owner_id,
                text=text,
                parse_mode="HTML",
            )
            return True
        except Exception as exc:
            logger.warning(f"Failed to send admin alert '{alert_type}': {exc}")
            return False
