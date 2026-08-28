"""Token acquisition for the three supported auth modes.

Modes:
  interactive       - MSAL PublicClientApplication, PKCE auth-code or device code,
                      with an OS-encrypted persistent token cache (DPAPI on Windows).
  managed_identity  - DefaultAzureCredential (system MI on Azure-hosted runs).
  service_principal - ConfidentialClientApplication; secret from env var only.

Public surface:
    get_graph_token(mode) -> str
    get_arm_token(mode, tenant_id) -> str   # tenant_id required for cross-tenant ARM
"""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Literal

from .errors import AuthError
from .logging_utils import safe_log

log = logging.getLogger(__name__)

AuthMode = Literal["interactive", "managed_identity", "service_principal", "azure_cli"]

GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]
ARM_SCOPES = ["https://management.azure.com/.default"]


def _cache_path() -> Path:
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant"
    base.mkdir(parents=True, exist_ok=True)
    return base / "msal_cache.bin"


def _load_msal_cache():  # type: ignore[no-untyped-def]
    """Return a persistent SerializableTokenCache backed by an OS-encrypted file."""
    import msal
    try:
        from msal_extensions import (
            FilePersistenceWithDataProtection,
            PersistedTokenCache,
        )
    except ImportError:
        log.warning("msal-extensions unavailable; using in-memory cache")
        return msal.SerializableTokenCache()

    persistence = FilePersistenceWithDataProtection(str(_cache_path()))
    return PersistedTokenCache(persistence)


def _interactive_app(tenant_id: str, client_id: str):  # type: ignore[no-untyped-def]
    import msal

    authority = f"https://login.microsoftonline.com/{tenant_id}"
    # Enable the WAM broker on Windows so tenants with Token Protection /
    # device-bound Conditional Access policies (AADSTS530084) can issue tokens
    # bound to the local Entra-joined / compliant device. Requires the
    # `pymsalruntime` package; if unavailable, fall back silently.
    kwargs: dict[str, object] = {
        "client_id": client_id,
        "authority": authority,
        "token_cache": _load_msal_cache(),
    }
    if sys.platform == "win32":
        try:
            import pymsalruntime  # noqa: F401
            kwargs["enable_broker_on_windows"] = True
        except ImportError:
            log.debug("pymsalruntime not installed; broker disabled")
    return msal.PublicClientApplication(**kwargs)  # type: ignore[arg-type]


def _console_window_handle() -> int:
    """Return a window handle suitable for MSAL broker interactive calls.

    MSAL requires a parent_window_handle when the broker is enabled. For CLI /
    server processes we use the console window. Returns 0 if not on Windows or
    if the API is unavailable, which makes MSAL fall back to in-app browser.
    """
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        h = ctypes.windll.kernel32.GetConsoleWindow()
        return int(h) if h else 0
    except Exception:
        return 0


def _acquire_interactive(scopes: list[str], tenant_id: str, client_id: str) -> str:
    app = _interactive_app(tenant_id, client_id)
    # Only consider cached accounts whose home tenant matches the requested authority.
    # MSAL's account list is shared across all authorities that use the same cache, so
    # blindly using accounts[0] can carry a login_hint from a different tenant into a
    # cross-tenant ARM call -- which Entra rejects as AADSTS90013.
    matching_accounts = [
        a for a in app.get_accounts()
        if str(a.get("home_account_id", "")).lower().endswith("." + tenant_id.lower())
    ]
    result = None
    if matching_accounts:
        result = app.acquire_token_silent(scopes, account=matching_accounts[0])
    if not result:
        # Force the account picker so no stale hint from another tenant leaks through.
        try:
            interactive_kwargs: dict[str, object] = {
                "scopes": scopes,
                "prompt": "select_account",
            }
            # Required when the WAM broker is enabled on Windows. Harmless otherwise.
            hwnd = _console_window_handle()
            if hwnd:
                interactive_kwargs["parent_window_handle"] = hwnd
            result = app.acquire_token_interactive(**interactive_kwargs)
        except Exception:
            flow = app.initiate_device_flow(scopes=scopes)
            if "user_code" not in flow:
                raise AuthError("failed to start device-code flow")
            log.info("Device code flow: visit %s and enter code %s",
                     flow.get("verification_uri"), flow.get("user_code"))
            result = app.acquire_token_by_device_flow(flow)

    if not result or "access_token" not in result:
        err_code = result.get("error", "unknown") if result else "no_result"
        err_desc = result.get("error_description", "") if result else ""
        # Surface the AADSTS code so the API caller can display something actionable.
        log.warning("interactive auth failed: %s", safe_log(err_desc or err_code))
        raise AuthError(f"interactive token acquisition failed ({err_code}): {err_desc[:200]}")
    return str(result["access_token"])


def _acquire_managed_identity(scopes: list[str]) -> str:
    from azure.identity import DefaultAzureCredential

    try:
        cred = DefaultAzureCredential()
        token = cred.get_token(*scopes)
        return token.token
    except Exception as e:
        raise AuthError("managed identity token acquisition failed") from e


def _acquire_azure_cli(
    scopes: list[str], tenant_id: str | None = None, subscription: str | None = None,
) -> str:
    """Reuse the user's existing `az login` session.

    Many enterprise tenants enforce Conditional Access policies (e.g. token
    protection, device compliance) that block generic public clients. The
    Azure CLI's broker-based sign-in usually satisfies those policies, so we
    can piggyback on its already-issued tokens via AzureCliCredential.

    Pass `subscription` to force the CLI to use the user account associated
    with that subscription -- necessary when the active `az` context's user
    does not exist in the target tenant (AADSTS90072).
    """
    try:
        from azure.identity import AzureCliCredential
    except ImportError as e:
        raise AuthError("azure-identity not installed") from e

    try:
        # `az` rejects passing BOTH --tenant and --subscription. Prefer subscription
        # when both are supplied (it implies the tenant unambiguously and forces the
        # right user when multiple identities are signed in).
        kwargs: dict[str, str] = {}
        if subscription:
            kwargs["subscription"] = subscription
        elif tenant_id:
            kwargs["tenant_id"] = tenant_id
        cred = AzureCliCredential(**kwargs) if kwargs else AzureCliCredential()
        token = cred.get_token(*scopes)
        return token.token
    except Exception as e:
        raise AuthError(
            "Azure CLI auth failed. Make sure the Azure CLI is installed and you have run "
            f"`az login{' --tenant ' + tenant_id if tenant_id else ''}` recently. "
            f"Underlying error: {e}"
        ) from e


def _acquire_service_principal(scopes: list[str], tenant_id: str, client_id: str) -> str:
    import msal

    secret = os.getenv("AAD_CLIENT_SECRET")
    if not secret:
        raise AuthError("service_principal mode requires AAD_CLIENT_SECRET env var")
    authority = f"https://login.microsoftonline.com/{tenant_id}"
    app = msal.ConfidentialClientApplication(
        client_id=client_id, client_credential=secret, authority=authority,
    )
    result = app.acquire_token_for_client(scopes=scopes)
    if not result or "access_token" not in result:
        raise AuthError("service principal token acquisition failed")
    return str(result["access_token"])


def _require_env(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise AuthError(f"missing required env var: {name}")
    return val


# Microsoft's public well-known multi-tenant client IDs. Falling back to one of
# these lets users run interactive flows without registering their own Entra app.
# `az login` uses AZURE_CLI_CLIENT_ID; it consents to the same delegated scopes
# we need (ARM user_impersonation, Graph .default) for any tenant the user can
# sign into, including B2B guest tenants.
AZURE_CLI_CLIENT_ID = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"
_PLACEHOLDER_VALUES = {"", "<your-app-registration-guid>", "<your-aad-client-id>"}


def _resolve_interactive_client_id() -> str:
    raw = (os.getenv("AAD_CLIENT_ID") or "").strip()
    if raw and raw not in _PLACEHOLDER_VALUES:
        return raw
    log.info("AAD_CLIENT_ID unset/placeholder; falling back to Azure CLI public client.")
    return AZURE_CLI_CLIENT_ID


def _resolve_home_tenant() -> str:
    raw = (os.getenv("AAD_TENANT_ID") or "").strip()
    if raw and raw not in {"", "<your-home-tenant-guid>"}:
        return raw
    # `organizations` lets MSAL dispatch to whichever work account the user picks.
    log.info("AAD_TENANT_ID unset/placeholder; using 'organizations' authority.")
    return "organizations"


def get_graph_token(
    mode: AuthMode = "interactive", *, tenant_id: str | None = None,
    subscription: str | None = None,
) -> str:
    """Acquire a Microsoft Graph access token using the configured auth mode.

    When `tenant_id` is provided, the token is requested from that tenant -
    important for SharePoint, since the user's `az login` default tenant may
    not have an SPO license while the target site lives in a different one.
    `subscription` forces AzureCliCredential to use the user tied to that
    subscription, avoiding AADSTS90072 when the active `az` context is in a
    different tenant.
    """
    if mode == "managed_identity":
        return _acquire_managed_identity(GRAPH_SCOPES)
    if mode == "azure_cli":
        return _acquire_azure_cli(GRAPH_SCOPES, tenant_id=tenant_id, subscription=subscription)
    if mode == "service_principal":
        tenant_id = _require_env("AAD_TENANT_ID")
        client_id = _require_env("AAD_CLIENT_ID")
        return _acquire_service_principal(GRAPH_SCOPES, tenant_id, client_id)
    # Interactive: prefer Azure CLI when no dedicated app registration is configured,
    # because the public Azure CLI client is often the only one allowed by tenant CA
    # policies (token protection, etc.). Fall back to MSAL browser flow on failure.
    if not _has_custom_app_registration():
        try:
            return _acquire_azure_cli(GRAPH_SCOPES, tenant_id=tenant_id, subscription=subscription)
        except AuthError as e:
            log.info("azure_cli path unavailable (%s); falling back to MSAL browser flow", e)
    return _acquire_interactive(
        GRAPH_SCOPES, tenant_id or _resolve_home_tenant(), _resolve_interactive_client_id()
    )


def _extract_token_tid(token: str) -> str | None:
    """Return the `tid` claim from a JWT access token, or None if it cannot be parsed.

    We do NOT verify the signature - we only need to know which tenant issued the
    token to detect cross-tenant mix-ups. Token values are never logged.
    """
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return None
        payload_b64 = parts[1]
        # JWT uses base64url without padding.
        padding = "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + padding))
        tid = payload.get("tid")
        return str(tid).lower() if tid else None
    except Exception:
        return None


def _assert_token_tenant(token: str, expected_tenant: str | None) -> None:
    """Raise AuthError if the token's tid claim does not match expected_tenant.

    Only enforced when expected_tenant looks like a GUID (tenant IDs by domain or
    "organizations" can't be compared directly to the tid claim).
    """
    if not expected_tenant:
        return
    want = expected_tenant.strip().lower()
    # Skip the check for non-GUID authorities (e.g. "organizations", "common",
    # or contoso.onmicrosoft.com) where tid won't lexically match.
    if want in {"organizations", "common", "consumers"} or "." in want:
        return
    if len(want) != 36 or want.count("-") != 4:
        return
    actual = _extract_token_tid(token)
    if actual and actual != want:
        raise AuthError(
            f"token was issued for tenant {actual[:8]}... but the customer tenant "
            f"requested was {want[:8]}.... Run `az login --tenant {want}` or sign in "
            "to the customer tenant when prompted."
        )


def get_arm_token(mode: AuthMode = "interactive", tenant_id: str | None = None) -> str:
    """Acquire an ARM access token. For customer tenants, pass that tenant_id explicitly."""
    if mode == "managed_identity":
        token = _acquire_managed_identity(ARM_SCOPES)
        _assert_token_tenant(token, tenant_id)
        return token
    if mode == "azure_cli":
        token = _acquire_azure_cli(ARM_SCOPES, tenant_id=tenant_id)
        _assert_token_tenant(token, tenant_id)
        return token
    if mode == "service_principal":
        home_tenant = tenant_id or _require_env("AAD_TENANT_ID")
        client_id = _require_env("AAD_CLIENT_ID")
        token = _acquire_service_principal(ARM_SCOPES, home_tenant, client_id)
        _assert_token_tenant(token, tenant_id)
        return token
    # Interactive mode: try Azure CLI first when no custom app registration is set.
    # If the CLI returns a token for the wrong tenant (common when the user has only
    # run `az login` against their home tenant), treat it as an AuthError so we fall
    # through to the MSAL browser flow targeted at the customer tenant.
    if not _has_custom_app_registration():
        try:
            token = _acquire_azure_cli(ARM_SCOPES, tenant_id=tenant_id)
            _assert_token_tenant(token, tenant_id)
            return token
        except AuthError as e:
            log.info("azure_cli path unavailable (%s); falling back to MSAL browser flow", e)
    home_tenant = tenant_id or _resolve_home_tenant()
    token = _acquire_interactive(ARM_SCOPES, home_tenant, _resolve_interactive_client_id())
    _assert_token_tenant(token, tenant_id)
    return token


def _has_custom_app_registration() -> bool:
    raw = (os.getenv("AAD_CLIENT_ID") or "").strip()
    return bool(raw) and raw not in _PLACEHOLDER_VALUES
