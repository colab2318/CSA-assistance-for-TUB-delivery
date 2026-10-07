"""Typed exception hierarchy. Never raise bare Exception in app/."""

from __future__ import annotations


class TUBAssistantError(Exception):
    """Base error for all CSA TUB Assistant failures."""


class AuthError(TUBAssistantError):
    """Authentication or token acquisition failure."""


class SharePointError(TUBAssistantError):
    """Microsoft Graph / SharePoint I/O failure."""


class PPTXReadError(TUBAssistantError):
    """Failure reading or parsing a PPTX deck."""


class PPTXWriteError(TUBAssistantError):
    """Failure writing the augmented PPTX."""


class TOCError(TUBAssistantError):
    """TOC parsing or reconciliation failure."""


class GenerationError(TUBAssistantError):
    """LLM generation or schema validation failure."""


class InventoryError(TUBAssistantError):
    """Customer Azure inventory query failure."""


class ACRError(TUBAssistantError):
    """Customer Azure consumption (ACR) export could not be read or analyzed."""
