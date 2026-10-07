"""Safe logging helpers. Never log secrets, tokens, prompts, or slide content."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from typing import Any

_SENSITIVE_KEYS = {
    "password",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "authorization",
    "client_secret",
    "api_key",
    "subscription_id",
    "tenant_id",
    "customer_tenant_id",
    "resource_id",
    "prompt",
    "response",
    "slide_body",
    "notes",
}

_GUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def _hash(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _redact_str(value: str) -> str:
    value = _GUID_RE.sub(lambda m: _hash(m.group(0)), value)
    return _EMAIL_RE.sub(lambda m: _hash(m.group(0).casefold()), value)


def redact_text(value: str) -> str:
    """Hash GUIDs (tenant/subscription/object IDs) and e-mail addresses/UPNs in free text."""
    return _redact_str(value)


def safe_log(obj: Any) -> Any:
    """Recursively redact known-sensitive keys and inline GUIDs."""
    if isinstance(obj, dict):
        return {
            k: (_hash(str(v)) if k.lower() in _SENSITIVE_KEYS else safe_log(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [safe_log(v) for v in obj]
    if isinstance(obj, str):
        return _redact_str(obj)
    return obj


def configure_logging(level: str | None = None, fmt: str | None = None) -> None:
    """Configure root logger. fmt = 'human' (default) or 'json'."""
    level = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    fmt = (fmt or os.getenv("LOG_FORMAT") or "human").lower()
    handler = logging.StreamHandler()
    if fmt == "json":
        handler.setFormatter(
            logging.Formatter('{"time":"%(asctime)s","level":"%(levelname)s",'
                              '"logger":"%(name)s","msg":"%(message)s"}')
        )
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s")
        )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
