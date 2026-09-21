from __future__ import annotations

import logging

import pytest

from app.aoai_client import AzureOpenAIChatClient, AzureOpenAIEmbeddingsClient, _client
from app.errors import AuthError, GenerationError


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    _client.cache_clear()


def test_missing_endpoint_raises_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT", raising=False)
    with pytest.raises(AuthError):
        AzureOpenAIChatClient()


def test_missing_embedding_deployment_raises_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.openai.azure.com/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")
    monkeypatch.delenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", raising=False)

    with pytest.raises(AuthError, match="AZURE_OPENAI_EMBEDDING_DEPLOYMENT"):
        AzureOpenAIEmbeddingsClient()


def test_foundry_v1_gateway_uses_subscription_key_without_direct_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv(
        "AI_GATEWAY_ENDPOINT",
        "https://example.azure-api.net/openai/v1",
    )
    monkeypatch.setenv("AI_GATEWAY_SUBSCRIPTION_KEY", "gateway-secret")

    client = AzureOpenAIChatClient()

    assert str(client._client.base_url) == "https://example.azure-api.net/openai/v1/"
    assert client._client.default_headers["Ocp-Apim-Subscription-Key"] == "gateway-secret"
    assert client._client.auth_headers == {}


def test_gateway_endpoint_and_key_must_be_configured_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-test")
    monkeypatch.setenv("AI_GATEWAY_ENDPOINT", "https://example.azure-api.net/openai/v1")
    monkeypatch.delenv("AI_GATEWAY_SUBSCRIPTION_KEY", raising=False)

    with pytest.raises(AuthError, match="must be configured together"):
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


def test_foundry_v1_uses_responses_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "AZURE_OPENAI_ENDPOINT",
        "https://example.services.ai.azure.com/openai/v1",
    )
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-6-astra")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")  # noqa: S105
    client = AzureOpenAIChatClient()
    captured: dict[str, object] = {}

    class _Resp:
        output_text = '{"ok": true}'

    def fake_create(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(client._client.responses, "create", fake_create)

    assert client.complete_json("system", "user") == '{"ok": true}'
    assert captured["model"] == "gpt-6-astra"
    assert captured["instructions"] == "system"
    assert captured["input"] == "Return the response as JSON.\n\nuser"
    assert captured["text"] == {"format": {"type": "json_object"}}
    assert "temperature" not in captured


def test_foundry_v1_chat_uses_responses_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "AZURE_OPENAI_ENDPOINT",
        "https://example.services.ai.azure.com/openai/v1",
    )
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "gpt-5.4")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "FAKE-KEY-DO-NOT-LOG")  # noqa: S105
    client = AzureOpenAIChatClient()
    captured: dict[str, object] = {}

    class _Resp:
        output_text = "OK"

    def fake_create(**kwargs: object) -> _Resp:
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(client._client.responses, "create", fake_create)
    output = client.chat(
        [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Hello"},
        ],
        max_tokens=64,
    )

    assert output == "OK"
    assert captured["instructions"] == "Be concise."
    assert captured["input"] == [{"role": "user", "content": "Hello"}]
    assert captured["max_output_tokens"] == 64
    assert "temperature" not in captured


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
