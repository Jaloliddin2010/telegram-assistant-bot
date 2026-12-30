from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Optional

logger = logging.getLogger("gemini")


class GeminiError(Exception):
    """Base exception for Gemini operations."""
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.detail = detail


class GeminiTimeout(GeminiError):
    """Raised when a Gemini request times out."""
    pass


class GeminiAuthError(GeminiError):
    """Raised when Gemini authentication fails."""
    def __init__(self, message: str, detail: str = ""):
        super().__init__(message, detail)


class GeminiLimitError(GeminiError):
    """Raised when Gemini quota or rate limits are reached."""
    def __init__(
        self,
        detail: str,
        resets_at: Optional[float] = None,
        reset_text: Optional[str] = None,
    ):
        msg = "Gemini usage limit reached"
        if reset_text:
            msg += f" (resets {reset_text})"
        elif resets_at:
            msg += f" (resets at {time.strftime('%H:%M:%S', time.localtime(resets_at))})"
        super().__init__(msg, detail)
        self.resets_at = resets_at
        self.reset_text = reset_text


def redact_text(text: str, secret: str) -> str:
    """Replace occurrences of secret with [REDACTED]."""
    if not secret or len(secret) < 4:
        return text
    return text.replace(secret, "[REDACTED]")


def classify_failure(
    message: str,
    status: Optional[int] = None,
    secret: str = "",
) -> GeminiError:
    """Classify an error message and status code into a typed exception."""
    cleaned = redact_text(message, secret)

    # 1. Rate limit / quota exceeded
    limit_patterns = [
        r"429",
        r"resource[ _-]?exhausted",
        r"quota[ _-]?exceeded",
        r"rate[ _-]?limit",
        r"too many requests",
    ]
    if status == 429 or any(re.search(p, cleaned, re.IGNORECASE) for p in limit_patterns):
        # Extract reset epoch or text if available
        resets_at: Optional[float] = None
        reset_text: Optional[str] = None

        epoch_match = re.search(r"\|(\d{10})", cleaned)
        if epoch_match:
            try:
                resets_at = float(epoch_match.group(1))
            except ValueError:
                pass

        reset_text_match = re.search(r"resets?\s+([^\n\r]+)", cleaned, re.IGNORECASE)
        if reset_text_match:
            reset_text = reset_text_match.group(1).strip()

        clean_detail = re.sub(r"\|\d{10}", "", cleaned).strip()[:300]
        return GeminiLimitError(clean_detail, resets_at=resets_at, reset_text=reset_text)

    # 2. Authentication / API key error
    auth_patterns = [
        r"401",
        r"403",
        r"unauthenticated",
        r"permission[ _-]?denied",
        r"api[ _-]?key[ _-]?invalid",
        r"invalid[ _-]?api[ _-]?key",
        r"api key not found",
    ]
    if status in (401, 403) or any(re.search(p, cleaned, re.IGNORECASE) for p in auth_patterns):
        return GeminiAuthError(
            "Gemini API key is invalid or unauthorized. Please verify GEMINI_API_KEY from Google AI Studio.",
            detail=cleaned[:300],
        )

    # 3. Model not found (404)
    if status == 404 or re.search(r"\b404\b|not[ _-]?found", cleaned, re.IGNORECASE):
        return GeminiError(
            f"Gemini model not found (404). Verify GEMINI_MODEL. Detail: {cleaned[:300]}",
            detail=cleaned[:300],
        )

    # 4. Generic error
    return GeminiError(cleaned[:500], detail=cleaned[:300])


class GeminiClient:
    """Client for calling Google Gemini models."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = "gemini-3.5-flash-lite",
        temperature: float = 0.7,
        timeout: int = 60,
        auth_label: str = "",
    ):
        self._api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.auth_label = auth_label or ("configured" if api_key else "missing")
        self._sdk_client: Any = None

    def __repr__(self) -> str:
        return (
            f"GeminiClient(model='{self.model}', "
            f"temperature={self.temperature}, timeout={self.timeout}, "
            f"auth='{self.auth_label}')"
        )

    def _get_sdk_client(self) -> Any:
        if self._sdk_client is None:
            if not self._api_key:
                raise GeminiAuthError(
                    "No GEMINI_API_KEY configured. Please get an API key from https://aistudio.google.com/ "
                    "and add it to your .env file or Railway variables."
                )
            try:
                from google import genai
                from google.genai import types

                per_attempt_ms = int(min(float(self.timeout), 20.0) * 1000)
                http_opts = types.HttpOptions(timeout=per_attempt_ms)
                self._sdk_client = genai.Client(api_key=self._api_key, http_options=http_opts)
            except ImportError:
                raise GeminiError(
                    "google-genai package is not installed. Run: pip install google-genai"
                )
        return self._sdk_client

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Generate response given system prompt and user conversation prompt."""
        if not self._api_key:
            raise GeminiAuthError("GEMINI_API_KEY is not configured.")

        deadline = time.monotonic() + self.timeout

        async def _call() -> str:
            client = self._get_sdk_client()

            max_retries = 3
            last_err: Optional[Exception] = None

            for attempt in range(max_retries):
                time_left = deadline - time.monotonic()
                if time_left <= 0:
                    raise GeminiTimeout(f"Gemini request timed out after {self.timeout}s.")

                per_attempt_sec = max(0.01, min(time_left, 20.0))

                config = None
                try:
                    from google.genai import types

                    config = types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        temperature=self.temperature,
                        http_options=types.HttpOptions(
                            timeout=int(per_attempt_sec * 1000)
                        ),
                    )
                except Exception:
                    config = None

                try:
                    call_kwargs: dict[str, Any] = {
                        "model": self.model,
                        "contents": user_prompt,
                    }
                    if config is not None:
                        call_kwargs["config"] = config

                    resp = await asyncio.wait_for(
                        asyncio.to_thread(
                            client.models.generate_content,
                            **call_kwargs,
                        ),
                        timeout=per_attempt_sec,
                    )
                    if not resp or not resp.text:
                        logger.error(
                            "Gemini returned empty/None response (model=%s, attempt=%d/%d).",
                            self.model,
                            attempt + 1,
                            max_retries,
                        )
                        raise GeminiError("Gemini returned an empty response.")
                    return str(resp.text).strip()
                except (asyncio.TimeoutError, TimeoutError) as te:
                    last_err = te
                    time_left = deadline - time.monotonic()
                    if attempt < max_retries - 1 and time_left > 1.5:
                        await asyncio.sleep(min(1.0, time_left / 2.0))
                        continue
                    raise GeminiTimeout(f"Gemini request timed out after {self.timeout}s.") from te
                except Exception as e:
                    last_err = e
                    err_str = str(e)
                    is_transient = (
                        "503" in err_str
                        or "500" in err_str
                        or "UNAVAILABLE" in err_str
                        or "high demand" in err_str
                        or "timeout" in err_str.lower()
                        or "connection" in err_str.lower()
                    )
                    time_left = deadline - time.monotonic()
                    if is_transient and attempt < max_retries - 1 and time_left > 2.0:
                        await asyncio.sleep(min(1.5 * (attempt + 1), time_left / 2.0))
                        continue
                    raise

            if last_err:
                raise last_err
            raise GeminiError("Failed to generate response after retries.")

        try:
            return await asyncio.wait_for(_call(), timeout=self.timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise GeminiTimeout(f"Gemini request timed out after {self.timeout}s.")
        except GeminiError:
            raise
        except Exception as e:
            err_msg = str(e)
            status_code: Optional[int] = None
            if hasattr(e, "code"):
                try:
                    status_code = int(e.code)
                except (ValueError, TypeError):
                    pass
            raise classify_failure(err_msg, status=status_code, secret=self._api_key) from e

    async def generate_image(self, prompt: str, aspect_ratio: str = "1:1") -> bytes:
        """Generate an image using Gemini Developer API (Nano Banana models)."""
        if not self._api_key:
            raise GeminiAuthError("GEMINI_API_KEY is not configured.")

        client = self._get_sdk_client()

        def _call_gemini_image() -> bytes:
            import base64

            candidate_models = [
                "gemini-nano-banana-2.1",
                "gemini-3.1-flash-lite-image",
                "gemini-3-pro-image",
            ]
            last_ex: Optional[Exception] = None

            for m in candidate_models:
                try:
                    inter = client.interactions.create(
                        model=m,
                        input=prompt,
                    )
                    out_img = getattr(inter, "output_image", None)
                    if out_img:
                        b64_data = getattr(out_img, "data", None)
                        if isinstance(out_img, dict) and not b64_data:
                            b64_data = out_img.get("data")
                        if b64_data:
                            return base64.b64decode(b64_data)

                    # Check steps if output_image property was not populated
                    steps = getattr(inter, "steps", None) or []
                    for step in reversed(steps):
                        content = getattr(step, "content", None) or []
                        for item in content:
                            item_type = getattr(item, "type", None) if not isinstance(item, dict) else item.get("type")
                            if item_type == "image":
                                b64_val = getattr(item, "data", None) if not isinstance(item, dict) else item.get("data")
                                if b64_val:
                                    return base64.b64decode(b64_val)
                except Exception as e_model:
                    last_ex = e_model
                    logger.warning(f"Image generation failed with model '{m}': {e_model}")
                    continue

            if last_ex:
                raise GeminiError(f"Image generation failed: {last_ex}")
            raise GeminiError("No image was returned by Gemini image models.")

        try:
            return await asyncio.wait_for(asyncio.to_thread(_call_gemini_image), timeout=90)
        except (asyncio.TimeoutError, TimeoutError):
            raise GeminiTimeout("Image generation timed out after 90s.")
        except GeminiError:
            raise
        except Exception as e:
            raise GeminiError(f"Image generation failed: {e}")

    async def inspect(self) -> dict[str, Any]:
        """Perform a quick connectivity check without Telegram."""
        reply = await self.generate(
            system_prompt="Reply with exactly: OK",
            user_prompt="ping",
        )
        return {
            "auth": self.auth_label,
            "model": self.model,
            "reply": reply,
            "status": "healthy" if "OK" in reply else "unexpected_reply",
        }


def make_gemini_client(settings: Any) -> GeminiClient:
    """Create GeminiClient from settings."""
    return GeminiClient(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        temperature=settings.gemini_temperature,
        timeout=settings.gemini_timeout_seconds,
        auth_label=settings.gemini_auth_mode,
    )
