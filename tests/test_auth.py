from __future__ import annotations

import logging

import pytest

from app import auth
from app.errors import AuthError


def test_get_graph_token_missing_env_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no env config and both fallbacks blocked, interactive auth must raise."""
    monkeypatch.delenv("AAD_TENANT_ID", raising=False)
    monkeypatch.delenv("AAD_CLIENT_ID", raising=False)
    # Force azure_cli fallback to fail so we exercise the MSAL path's error handling.
    monkeypatch.setattr(auth, "_acquire_azure_cli",
                        lambda *_a, **_k: (_ for _ in ()).throw(AuthError("no az")))
    monkeypatch.setattr(auth, "_acquire_interactive",
                        lambda *_a, **_k: (_ for _ in ()).throw(AuthError("no msal")))
    with pytest.raises(AuthError):
        auth.get_graph_token("interactive")


def test_service_principal_requires_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AAD_TENANT_ID", "11111111-1111-1111-1111-111111111111")
    monkeypatch.setenv("AAD_CLIENT_ID", "22222222-2222-2222-2222-222222222222")
    monkeypatch.delenv("AAD_CLIENT_SECRET", raising=False)
    with pytest.raises(AuthError):
        auth.get_graph_token("service_principal")


def test_managed_identity_failure_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Cred:
        def get_token(self, *_: str) -> object:
            raise RuntimeError("no MI available")

    monkeypatch.setattr(auth, "DefaultAzureCredential", _Cred, raising=False)
    # Inject our fake DefaultAzureCredential into the module under test by patching the import site.
    monkeypatch.setattr("azure.identity.DefaultAzureCredential", _Cred)
    with pytest.raises(AuthError):
        auth.get_graph_token("managed_identity")


def test_interactive_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AAD_TENANT_ID", "11111111-1111-1111-1111-111111111111")
    monkeypatch.setenv("AAD_CLIENT_ID", "22222222-2222-2222-2222-222222222222")

    class _App:
        def get_accounts(self) -> list[str]:
            return []

        def initiate_device_flow(self, scopes: list[str]) -> dict:
            return {"user_code": "ABC", "verification_uri": "https://example", "message": ""}

        def acquire_token_interactive(self, scopes: list[str], **_: object) -> dict:
            return {"access_token": "TOKEN-OK"}

        def acquire_token_silent(self, scopes: list[str], account: object) -> None:
            return None

    monkeypatch.setattr(auth, "_interactive_app", lambda *_: _App())
    token = auth.get_graph_token("interactive")
    assert token == "TOKEN-OK"


def test_no_secret_in_logs_on_sp_path(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    secret = "client-secret-must-not-leak"  # noqa: S105
    monkeypatch.setenv("AAD_TENANT_ID", "11111111-1111-1111-1111-111111111111")
    monkeypatch.setenv("AAD_CLIENT_ID", "22222222-2222-2222-2222-222222222222")
    monkeypatch.setenv("AAD_CLIENT_SECRET", secret)

    class _App:
        def __init__(self, *a: object, **k: object) -> None:
            pass

        def acquire_token_for_client(self, scopes: list[str]) -> dict:
            return {"access_token": "ok"}

    import msal  # type: ignore[import-not-found]
    monkeypatch.setattr(msal, "ConfidentialClientApplication", _App)
    with caplog.at_level(logging.DEBUG, logger="app.auth"):
        auth.get_graph_token("service_principal")
    assert all(secret not in rec.getMessage() for rec in caplog.records)
