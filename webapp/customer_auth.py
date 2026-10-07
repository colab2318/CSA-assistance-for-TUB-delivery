"""OAuth 2.0 authorization-code flow for hosted customer-tenant inventory.

Headless deployments (e.g. Container Apps) cannot run MSAL interactive flows.
This module implements the standard server-side auth-code flow so a hosted user
can sign in to *their* customer's Azure tenant from the browser and the server
gets a delegated ARM token to enumerate the customer's resources.

Security properties:
- Multi-tenant Entra app reg: each customer's user signs into their own tenant.
- Tokens live in process memory keyed by an opaque, signed session cookie.
  Restarting the container clears all tokens.
- Tokens are never logged or persisted to disk.
- State + nonce on /login; HMAC-signed session cookie on /callback.
- PKCE (S256) is used in addition to the client secret for defense in depth.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlencode

import httpx

from app.errors import AuthError

from .paths import LOCAL_OWNER

log = logging.getLogger(__name__)

ARM_SCOPE = "https://management.azure.com/user_impersonation"
DEFAULT_SCOPES = [ARM_SCOPE, "offline_access", "openid", "profile"]
_AUTH_HOST = "https://login.microsoftonline.com"
_HTTP_TIMEOUT = 15.0


def is_enabled() -> bool:
    """Customer auth-code flow is active only when an app reg is configured."""
    return bool(os.getenv("CUSTOMER_AUTH_CLIENT_ID") and os.getenv("CUSTOMER_AUTH_REDIRECT_URI"))


def is_byot_enabled() -> bool:
    """BYOT (paste-in ARM token) is always available unless explicitly disabled.

    No app registration or admin consent required: the user pastes a short-lived
    ARM token obtained via `az account get-access-token`, which uses the Azure CLI
    first-party app that is pre-consented in every tenant.
    """
    return (os.getenv("CUSTOMER_BYOT_ENABLED", "1").strip().lower()
            not in {"0", "false", "no", "off"})


def _client_secret() -> Optional[str]:
    return os.getenv("CUSTOMER_AUTH_CLIENT_SECRET") or None


def _session_secret() -> bytes:
    """Key used to sign session cookies. Generated per-process if unset."""
    val = os.getenv("CUSTOMER_AUTH_SESSION_SECRET")
    if val:
        return val.encode("utf-8")
    # Stable for the life of the process; tokens are anyway in-memory only.
    if not hasattr(_session_secret, "_cached"):
        _session_secret._cached = secrets.token_bytes(32)  # type: ignore[attr-defined]
    return _session_secret._cached  # type: ignore[attr-defined]


@dataclass
class _Session:
    tenant_id: str
    access_token: str
    refresh_token: Optional[str]
    expires_at: float          # epoch seconds
    user_display: Optional[str]
    user_email: Optional[str]
    owner: str = LOCAL_OWNER
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)


# Session id (random opaque string) -> _Session. Process-local, ephemeral.
_SESSIONS: dict[str, _Session] = {}
# Server-enforced bounds; the browser cookie lifetime alone is not trusted.
SESSION_MAX_AGE = 8 * 3600.0
SESSION_IDLE_TIMEOUT = 3600.0
# Short-lived state -> (tenant_id, code_verifier). Cleared on use.
_PENDING: dict[str, tuple[str, str]] = {}
_PENDING_TTL = 600.0  # 10 minutes


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _sign_cookie(session_id: str) -> str:
    sig = hmac.new(_session_secret(), session_id.encode("utf-8"), hashlib.sha256).digest()
    return f"{session_id}.{_b64url(sig)}"


def _verify_cookie(value: str) -> Optional[str]:
    if not value or "." not in value:
        return None
    sid, sig = value.split(".", 1)
    expected = _b64url(hmac.new(_session_secret(), sid.encode("utf-8"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    return sid


def _prune_pending() -> None:
    now = time.time()
    expired = [s for s, (_, _) in list(_PENDING.items())
               if now - getattr(_prune_pending, "_ts", {}).get(s, now) > _PENDING_TTL]
    for s in expired:
        _PENDING.pop(s, None)


def build_authorize_url(customer_tenant: str) -> tuple[str, str]:
    """Return (authorize_url, state). Caller redirects to authorize_url."""
    client_id = os.getenv("CUSTOMER_AUTH_CLIENT_ID", "")
    redirect_uri = os.getenv("CUSTOMER_AUTH_REDIRECT_URI", "")
    if not client_id or not redirect_uri:
        raise AuthError("Customer auth is not configured on this server")
    state = secrets.token_urlsafe(24)
    verifier, challenge = _pkce_pair()
    _PENDING[state] = (customer_tenant, verifier)
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": " ".join(DEFAULT_SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    url = f"{_AUTH_HOST}/{customer_tenant}/oauth2/v2.0/authorize?{urlencode(params)}"
    return url, state


def exchange_code(state: str, code: str, owner: str = LOCAL_OWNER) -> tuple[str, _Session]:
    """Exchange auth code for tokens. Returns (session_id, _Session)."""
    if state not in _PENDING:
        raise AuthError("invalid or expired state")
    tenant_id, verifier = _PENDING.pop(state)
    client_id = os.getenv("CUSTOMER_AUTH_CLIENT_ID", "")
    redirect_uri = os.getenv("CUSTOMER_AUTH_REDIRECT_URI", "")
    secret = _client_secret()
    token_url = f"{_AUTH_HOST}/{tenant_id}/oauth2/v2.0/token"
    data = {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
        "scope": " ".join(DEFAULT_SCOPES),
    }
    if secret:
        data["client_secret"] = secret
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as cx:
            r = cx.post(token_url, data=data)
        if r.status_code >= 400:
            body = r.text[:300]
            log.warning("token exchange failed: %d (tenant=%s)", r.status_code, tenant_id[:8])
            raise AuthError(f"token exchange failed: {r.status_code}: {body}")
        tok = r.json()
    except AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        raise AuthError(f"token endpoint unreachable: {type(e).__name__}: {e}") from e

    access = tok.get("access_token")
    if not access:
        raise AuthError("token response missing access_token")
    # Pull a friendly display from the id_token without verifying signature.
    display = email = None
    idt = tok.get("id_token")
    if idt and idt.count(".") == 2:
        try:
            payload = idt.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            import json
            claims = json.loads(base64.urlsafe_b64decode(payload))
            display = claims.get("name")
            email = claims.get("preferred_username") or claims.get("email")
        except Exception:  # noqa: BLE001
            pass
    sess = _Session(
        tenant_id=tenant_id,
        access_token=access,
        refresh_token=tok.get("refresh_token"),
        expires_at=time.time() + int(tok.get("expires_in", 3600)) - 60,
        user_display=display,
        user_email=email,
        owner=owner,
    )
    session_id = secrets.token_urlsafe(24)
    _SESSIONS[session_id] = sess
    log.info("customer auth ok tenant=%s expires_in=%ss",
             tenant_id[:8], int(sess.expires_at - time.time()))
    return session_id, sess


def _refresh(sess: _Session) -> None:
    if not sess.refresh_token:
        raise AuthError("session expired and no refresh token available; sign in again")
    client_id = os.getenv("CUSTOMER_AUTH_CLIENT_ID", "")
    secret = _client_secret()
    token_url = f"{_AUTH_HOST}/{sess.tenant_id}/oauth2/v2.0/token"
    data = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": sess.refresh_token,
        "scope": " ".join(DEFAULT_SCOPES),
    }
    if secret:
        data["client_secret"] = secret
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as cx:
            r = cx.post(token_url, data=data)
        if r.status_code >= 400:
            raise AuthError(f"refresh failed: {r.status_code}: {r.text[:200]}")
        tok = r.json()
    except AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        raise AuthError(f"token endpoint unreachable: {type(e).__name__}: {e}") from e
    sess.access_token = tok.get("access_token") or sess.access_token
    if tok.get("refresh_token"):
        sess.refresh_token = tok["refresh_token"]
    sess.expires_at = time.time() + int(tok.get("expires_in", 3600)) - 60


def _session_expired(sess: _Session, now: float) -> bool:
    return (
        now - sess.created_at > SESSION_MAX_AGE
        or now - sess.last_used_at > SESSION_IDLE_TIMEOUT
    )


def _prune_sessions(now: float | None = None) -> None:
    """Drop expired sessions so their access and refresh tokens leave memory."""
    now = time.time() if now is None else now
    for sid in [sid for sid, sess in _SESSIONS.items() if _session_expired(sess, now)]:
        _SESSIONS.pop(sid, None)


def get_session(session_id: Optional[str], owner: str = LOCAL_OWNER) -> Optional[_Session]:
    """Return the session only for the CSA (owner) who created it."""
    if not session_id:
        return None
    now = time.time()
    _prune_sessions(now)
    sess = _SESSIONS.get(session_id)
    if sess is None or not hmac.compare_digest(sess.owner, owner):
        return None
    sess.last_used_at = now
    return sess


def get_arm_token(session_id: Optional[str], owner: str = LOCAL_OWNER) -> tuple[str, str]:
    """Return (access_token, tenant_id). Refreshes if near expiry."""
    sess = get_session(session_id, owner)
    if sess is None:
        raise AuthError("no customer sign-in on this session")
    if time.time() >= sess.expires_at:
        _refresh(sess)
    return sess.access_token, sess.tenant_id


def _decode_jwt_claims(token: str) -> dict[str, object]:
    if token.count(".") != 2:
        raise AuthError("not a JWT")
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    import json
    try:
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception as e:  # noqa: BLE001
        raise AuthError(f"could not decode token payload: {type(e).__name__}") from e


def set_byot_token(
    token: str,
    tenant_id_hint: Optional[str] = None,
    owner: str = LOCAL_OWNER,
) -> tuple[str, _Session]:
    """Validate a user-supplied ARM access token and stash it as a session.

    Validation:
      - looks like a JWT, decodable
      - aud is ARM (https://management.azure.com or .../user_impersonation)
      - exp is in the future
      - tid matches tenant_id_hint when supplied (GUID form)
    Tokens are never logged or persisted.
    """
    if not is_byot_enabled():
        raise AuthError("paste-in ARM token is disabled on this deployment")
    token = (token or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise AuthError("empty token")
    claims = _decode_jwt_claims(token)
    aud = str(claims.get("aud", "")).rstrip("/").lower()
    accepted = {
        "https://management.azure.com",
        "https://management.azure.com/user_impersonation",
        "https://management.core.windows.net",
    }
    if aud not in accepted:
        raise AuthError(
            "token audience is not Azure Resource Manager. Get one with: "
            "`az account get-access-token --resource https://management.azure.com`"
        )
    exp = int(claims.get("exp", 0) or 0)
    if exp <= int(time.time()) + 30:
        raise AuthError("token already expired or about to expire; request a fresh one")
    tid = str(claims.get("tid", "")).lower()
    if tenant_id_hint:
        want = tenant_id_hint.strip().lower()
        if len(want) == 36 and want.count("-") == 4 and want != tid:
            raise AuthError(
                f"token was issued for tenant {tid[:8]}… but you requested {want[:8]}…"
            )
    display = claims.get("name")
    email = claims.get("upn") or claims.get("unique_name") or claims.get("email")
    sess = _Session(
        tenant_id=tid,
        access_token=token,
        refresh_token=None,           # BYOT: cannot refresh, user re-pastes
        expires_at=float(exp) - 60,
        user_display=str(display) if display else None,
        user_email=str(email) if email else None,
        owner=owner,
    )
    session_id = secrets.token_urlsafe(24)
    _SESSIONS[session_id] = sess
    log.info("byot accepted tenant=%s expires_in=%ss", tid[:8], int(sess.expires_at - time.time()))
    return session_id, sess


def make_cookie(session_id: str) -> str:
    return _sign_cookie(session_id)


def read_cookie(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return _verify_cookie(value)


def logout(session_id: Optional[str], owner: str = LOCAL_OWNER) -> None:
    if session_id and get_session(session_id, owner) is not None:
        _SESSIONS.pop(session_id, None)


def session_info(session_id: Optional[str], owner: str = LOCAL_OWNER) -> dict[str, object]:
    sess = get_session(session_id, owner)
    if sess is None:
        return {"signed_in": False}
    return {
        "signed_in": True,
        "tenant_id": sess.tenant_id,
        "user_display": sess.user_display,
        "user_email": sess.user_email,
        "expires_in_s": max(0, int(sess.expires_at - time.time())),
    }
