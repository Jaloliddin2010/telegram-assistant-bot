from __future__ import annotations

import asyncio
import pytest

from assistant.gemini_client import (
    GeminiAuthError,
    GeminiClient,
    GeminiError,
    GeminiLimitError,
    GeminiTimeout,
    classify_failure,
    redact_text,
)


def test_redact_text():
    secret = "AIzaSySecretKey12345"
    text = f"Error communicating with Gemini: invalid key {secret} in request."
    redacted = redact_text(text, secret)
    assert secret not in redacted
    assert "[REDACTED]" in redacted


def test_classify_failure_limit():
    secret = "SECRET_KEY_999"
    msg = f"Quota exceeded for model gemini-2.5-pro: RESOURCE_EXHAUSTED |1760000000 key={secret}"
    err = classify_failure(msg, status=429, secret=secret)
    assert isinstance(err, GeminiLimitError)
    assert err.resets_at == 1760000000.0
    assert secret not in str(err)
    assert secret not in err.detail

    # Test reset text pattern
    msg2 = "Rate limit hit, resets in 30 minutes"
    err2 = classify_failure(msg2, status=429)
    assert isinstance(err2, GeminiLimitError)
    assert "in 30 minutes" in (err2.reset_text or "")


def test_classify_failure_auth():
    secret = "AIzaSyBadKey"
    msg = f"API_KEY_INVALID: The provided API key {secret} is not valid."
    err = classify_failure(msg, status=400, secret=secret)
    assert isinstance(err, GeminiAuthError)
    assert secret not in str(err)
    assert "Google AI Studio" in err.message


def test_classify_failure_generic():
    msg = "Internal server error 500"
    err = classify_failure(msg, status=500)
    assert isinstance(err, GeminiError)
    assert not isinstance(err, (GeminiAuthError, GeminiLimitError))


def test_gemini_client_repr_redacts_key():
    client = GeminiClient(
        api_key="SUPER_SECRET_KEY_123",
        model="gemini-2.5-pro",
        temperature=0.5,
        auth_label="custom-auth",
    )
    rep = repr(client)
    assert "SUPER_SECRET_KEY_123" not in rep
    assert "gemini-2.5-pro" in rep
    assert "custom-auth" in rep


@pytest.mark.asyncio
async def test_gemini_client_generate_missing_key():
    client = GeminiClient(api_key="")
    with pytest.raises(GeminiAuthError, match="not configured"):
        await client.generate("system prompt", "user prompt")


@pytest.mark.asyncio
async def test_gemini_client_timeout(monkeypatch):
    import time
    client = GeminiClient(api_key="fake_key", timeout=0.01)

    class MockModels:
        def generate_content(self, *args, **kwargs):
            time.sleep(0.5)
            return None

    class MockSDKClient:
        models = MockModels()

    monkeypatch.setattr(client, "_get_sdk_client", lambda: MockSDKClient())

    with pytest.raises(GeminiTimeout, match="timed out"):
        await client.generate("system prompt", "user prompt")


@pytest.mark.asyncio
async def test_gemini_client_retry_success(monkeypatch):
    client = GeminiClient(api_key="fake_key", timeout=10)

    attempts = 0

    class MockResponse:
        text = "Qayta urinish muvaffaqiyatli bo'ldi!"

    class MockModels:
        def generate_content(self, *args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise Exception("503 Service Unavailable: High demand")
            return MockResponse()

    class MockSDKClient:
        models = MockModels()

    monkeypatch.setattr(client, "_get_sdk_client", lambda: MockSDKClient())

    reply = await client.generate("system prompt", "user prompt")
    assert reply == "Qayta urinish muvaffaqiyatli bo'ldi!"
    assert attempts == 2
