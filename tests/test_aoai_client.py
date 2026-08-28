from __future__ import annotations

import logging

import pytest

from app.aoai_client import AzureOpenAIChatClient, _client
from app.errors import AuthError, GenerationError


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    _client.cache_clear()


def test_missing_endpoint_raises_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT", raising=False)
    with pytest.raises(AuthError):
        AzureOpenAIChatClient()


def test_complete_json_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")  # noqa: S105
    client = AzureOpenAIChatClient()

    class _Choice:
        def __init__(self, content: str) -> None:
            self.message = type("M", (), {"content": content})()

    class _Resp:
        choices = [_Choice('{"ok": true}')]

    captured: dict[str, object] = {}

    def fake_create(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(client._client.chat.completions, "create", fake_create)
    out = client.complete_json("sys", "user")
    assert out == '{"ok": true}'
    assert captured["model"] == "gpt-test"
    assert captured["response_format"] == {"type": "json_object"}


def test_complete_json_empty_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")  # noqa: S105
    client = AzureOpenAIChatClient()

    class _Choice:
        message = type("M", (), {"content": None})()

    class _Resp:
        choices = [_Choice()]

    monkeypatch.setattr(client._client.chat.completions, "create", lambda **_: _Resp())
    with pytest.raises(GenerationError):
        client.complete_json("sys", "user")


def test_underlying_exception_wrapped_as_generation_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")  # noqa: S105
    client = AzureOpenAIChatClient()

    def boom(**_: object) -> object:
        raise RuntimeError("network down")

    monkeypatch.setattr(client._client.chat.completions, "create", boom)
    with pytest.raises(GenerationError):
        client.complete_json("sys", "user")


def test_no_secret_in_logs(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    secret = "super-secret-value-12345"  # noqa: S105
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", secret)
    with caplog.at_level(logging.DEBUG, logger="app.aoai_client"):
        AzureOpenAIChatClient()
    assert all(secret not in rec.getMessage() for rec in caplog.records)
