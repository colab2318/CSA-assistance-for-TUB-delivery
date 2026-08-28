"""Azure Updates source-of-truth fetcher and title-based index.

Pulls the public Azure Updates feed
(https://www.microsoft.com/releasecommunications/api/v2/azure) and exposes a
title-based lookup so the generator can ground each slide in the official
description, status, and GA date instead of inventing them.

The feed is cached on disk under ``%LOCALAPPDATA%/TUBAssistant/azure_updates.json``
for ``CACHE_TTL`` seconds. Network failures fall back to a stale cache when one
exists; the index is empty otherwise (the generator will simply skip grounding).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

API_URL = "https://www.microsoft.com/releasecommunications/api/v2/azure"
PAGE_SIZE = 100
MAX_PAGES = 200  # hard ceiling to bound runtime; well above typical feed size
CACHE_TTL = 24 * 3600  # 24 hours
HTTP_TIMEOUT = 30.0
USER_AGENT = "TUBAssistant/1.0 (+azure-updates ground truth)"


@dataclass(frozen=True)
class AzureUpdate:
    id: str
    title: str
    status: str
    description: str  # plain text, HTML stripped
    ga_date: str
    preview_date: str
    disclosure_date: str
    url: str


# --------------------------------------------------------------------------- #
# HTML stripping (no extra dep)
# --------------------------------------------------------------------------- #


class _Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _strip_html(s: str) -> str:
    if not s:
        return ""
    p = _Stripper()
    try:
        p.feed(s)
    except Exception:  # noqa: BLE001 - never let a malformed HTML kill us
        return re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", "".join(p.parts)).strip()


# --------------------------------------------------------------------------- #
# Title normalization & matching
# --------------------------------------------------------------------------- #

_NORM_RE = re.compile(r"[^a-z0-9]+")


def _normalize(title: str) -> str:
    return _NORM_RE.sub(" ", (title or "").lower()).strip()


def _tokens(title: str) -> set[str]:
    return {t for t in _normalize(title).split() if len(t) > 1}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# --------------------------------------------------------------------------- #
# Cache
# --------------------------------------------------------------------------- #


def _cache_path() -> Path:
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant"
    base.mkdir(parents=True, exist_ok=True)
    return base / "azure_updates.json"


def _read_cache(path: Path) -> tuple[list[dict], float] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("items", []), float(data.get("fetched_at", 0))
    except Exception as e:  # noqa: BLE001
        log.warning("azure_updates cache unreadable: %s", type(e).__name__)
        return None


def _write_cache(path: Path, items: list[dict]) -> None:
    try:
        path.write_text(
            json.dumps({"fetched_at": time.time(), "items": items}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as e:  # noqa: BLE001
        log.warning("azure_updates cache write failed: %s", type(e).__name__)


# --------------------------------------------------------------------------- #
# Fetch
# --------------------------------------------------------------------------- #


def _fetch_page(client: httpx.Client, skip: int) -> list[dict]:
    params = {"$top": PAGE_SIZE, "$skip": skip}
    resp = client.get(API_URL, params=params)
    resp.raise_for_status()
    body = resp.json()
    if isinstance(body, dict):
        return list(body.get("value") or body.get("items") or [])
    if isinstance(body, list):
        return body
    return []


def _fetch_all_raw() -> list[dict]:
    items: list[dict] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    with httpx.Client(timeout=HTTP_TIMEOUT, headers=headers) as client:
        for page in range(MAX_PAGES):
            chunk = _fetch_page(client, page * PAGE_SIZE)
            if not chunk:
                break
            items.extend(chunk)
            if len(chunk) < PAGE_SIZE:
                break
    return items


def _coerce(raw: dict) -> AzureUpdate | None:
    title = (raw.get("title") or raw.get("name") or "").strip()
    if not title:
        return None
    upd_id = str(raw.get("id") or raw.get("featureId") or "")
    desc = _strip_html(raw.get("description") or raw.get("shortDescription") or "")
    status = (raw.get("status") or raw.get("releaseType") or "").strip()
    ga = (raw.get("generalAvailabilityDate") or raw.get("publicDisclosureAvailabilityDate") or "").strip()
    preview = (raw.get("publicPreviewDate") or "").strip()
    disclosure = (raw.get("publicDisclosureAvailabilityDate") or "").strip()
    url = ""
    if upd_id:
        url = f"https://azure.microsoft.com/en-us/updates/?id={upd_id}"
    return AzureUpdate(
        id=upd_id, title=title, status=status, description=desc,
        ga_date=ga, preview_date=preview, disclosure_date=disclosure, url=url,
    )


def fetch_azure_updates(*, force: bool = False, cache_path: Path | None = None) -> list[AzureUpdate]:
    """Return the full list of Azure Updates, served from cache when fresh.

    Network failures fall back to whatever cache exists. On total failure the
    return is an empty list - callers must treat the index as best-effort.
    """
    path = cache_path or _cache_path()
    cached = _read_cache(path)
    if cached and not force:
        items, fetched_at = cached
        if time.time() - fetched_at < CACHE_TTL:
            return [u for u in (_coerce(i) for i in items) if u is not None]

    try:
        raw_items = _fetch_all_raw()
        _write_cache(path, raw_items)
        return [u for u in (_coerce(i) for i in raw_items) if u is not None]
    except Exception as e:  # noqa: BLE001
        log.warning("azure_updates fetch failed (%s); using cache if available", type(e).__name__)
        if cached:
            items, _ = cached
            return [u for u in (_coerce(i) for i in items) if u is not None]
        return []


# --------------------------------------------------------------------------- #
# Index
# --------------------------------------------------------------------------- #


@dataclass
class UpdatesIndex:
    """Title-keyed index over a list of Azure Updates."""

    updates: list[AzureUpdate]
    _by_norm: dict[str, AzureUpdate]
    _tokens: list[tuple[set[str], AzureUpdate]]

    @classmethod
    def build(cls, updates: list[AzureUpdate]) -> "UpdatesIndex":
        by_norm: dict[str, AzureUpdate] = {}
        tokens: list[tuple[set[str], AzureUpdate]] = []
        for u in updates:
            n = _normalize(u.title)
            if n and n not in by_norm:
                by_norm[n] = u
            tokens.append((_tokens(u.title), u))
        return cls(updates=updates, _by_norm=by_norm, _tokens=tokens)

    def lookup(self, title: str, *, min_jaccard: float = 0.7) -> AzureUpdate | None:
        n = _normalize(title)
        if not n:
            return None
        if n in self._by_norm:
            return self._by_norm[n]
        # Substring fast path (TOC titles often pad/abbreviate the official one)
        for k, u in self._by_norm.items():
            if n in k or k in n:
                return u
        # Token-overlap fallback
        q = _tokens(title)
        if not q:
            return None
        best: AzureUpdate | None = None
        best_score = 0.0
        for toks, u in self._tokens:
            s = _jaccard(q, toks)
            if s > best_score:
                best, best_score = u, s
        return best if best_score >= min_jaccard else None


# --------------------------------------------------------------------------- #
# Prompt formatting
# --------------------------------------------------------------------------- #


def format_for_prompt(u: AzureUpdate, *, max_chars: int = 1200) -> str:
    """Compact, model-friendly rendering. Truncates the description hard."""
    desc = u.description
    if len(desc) > max_chars:
        desc = desc[:max_chars].rsplit(" ", 1)[0] + "…"
    parts = [f"Official title: {u.title}"]
    if u.status:
        parts.append(f"Status: {u.status}")
    if u.ga_date:
        parts.append(f"GA date: {u.ga_date}")
    elif u.preview_date:
        parts.append(f"Preview date: {u.preview_date}")
    if u.url:
        parts.append(f"Source: {u.url}")
    parts.append(f"Description: {desc}")
    return "\n".join(parts)


# Convenience for callers wanting raw-dict serialization (tests, debug):
def to_dict(u: AzureUpdate) -> dict:
    return asdict(u)
