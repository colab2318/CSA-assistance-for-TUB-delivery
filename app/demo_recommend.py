"""Evidence-based demo recommendations for Technical Update Briefing updates.

The analysis is deterministic: it searches authoritative Microsoft sources, checks that each
resource really describes the update, and detects which demo-enabling guidance the resources
contain (prerequisites, deployment steps, validation, cleanup, ...). Retrieved pages are treated
as untrusted data: they are only scanned for signals and short, sanitized excerpts, never sent to
a model and never executed. No deployment step is ever generated here.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from pydantic import BaseModel, Field

from .demo_docs import (
    SEARCH_URL,
    _build_queries,
    _extract_page_text,
    _get_checked,
    _is_learn_url,
    _is_official_product_url,
    _meaningful_words,
    _result_score,
    _topic_parts,
)

log = logging.getLogger(__name__)

RecommendationStatus = Literal["recommended", "possible_with_work", "not_recommended"]
Confidence = Literal["High", "Medium", "Low"]
Complexity = Literal["Low", "Medium", "High"]

STATUS_LABELS: dict[str, str] = {
    "recommended": "Recommended for Demo",
    "possible_with_work": "Demo Possible with Additional Work",
    "not_recommended": "Not Recommended for Demo Yet",
}

CACHE_TTL = 24 * 3600
CACHE_MAX_ITEMS = 500
OUTDATED_AFTER_DAYS = 730
MAX_QUERIES = 3
MAX_SEARCH_RESULTS = 8
MAX_PAGES = 8
MAX_PAGE_CHARS = 60000
MAX_ITEMS_PER_FIELD = 5
MAX_ITEM_CHARS = 240
HTTP_TIMEOUT = 12.0
MIN_RELEVANCE = 0.5
# A quickstart, lab, or sample must closely match the update to justify a recommendation.
HANDS_ON_RELEVANCE = 0.75
# The demo generator needs at least 10 concrete, click-level lab actions, so a recommendation
# must be backed by a Microsoft Learn procedure at least that long.
STEP_THRESHOLD = 10

# GitHub organizations operated by Microsoft whose repositories count as official samples.
_OFFICIAL_GITHUB_ORGS = frozenset(
    {"azure", "azure-samples", "microsoft", "microsoftlearning", "mslearn"}
)
_EXTRA_STOP_WORDS = frozenset(
    {"new", "now", "support", "supports", "supported", "general", "generally", "availability"}
)

_GUIDANCE_TYPES = frozenset(
    {"quickstart", "tutorial", "howto", "sample", "lab", "architecture", "documentation", "github"}
)
_HANDS_ON_TYPES = frozenset({"quickstart", "tutorial", "howto", "sample", "lab", "github"})
_ANNOUNCEMENT_TYPES = frozenset({"azure_update", "blog", "community_hub"})

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MARKUP_RE = re.compile(r"[<>`]")
_GUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_SECRET_RE = re.compile(
    r"(?i)\b(password|secret|token|api[ _-]?key|subscription[ _-]?id)\b\s*[:=]\s*\S+"
)
_INJECTION_RE = re.compile(
    r"(?i)\b(ignore (all |any )?(previous|prior|above)|disregard (the )?(previous|above)|"
    r"system prompt|you are now|act as)\b"
)
_STEP_RE = re.compile(
    r"^(?:assign|click|configure|create|deploy|enable|enter|go to|install|open|run|search|"
    r"select|set|sign in|type|upload|use|wait)\b",
    re.IGNORECASE,
)
_HEADING_WORDS = 7

_METHOD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Azure portal", re.compile(r"azure portal|portal\.azure\.com", re.IGNORECASE)),
    ("Azure CLI", re.compile(r"\baz [a-z][a-z-]+ ", re.IGNORECASE)),
    (
        "Azure PowerShell",
        re.compile(r"\b(?:new|set|get)-az[a-z]+|azure powershell", re.IGNORECASE),
    ),
    ("Bicep", re.compile(r"\bbicep\b", re.IGNORECASE)),
    ("ARM template", re.compile(r"arm template|resource manager template", re.IGNORECASE)),
    ("Terraform", re.compile(r"\bterraform\b", re.IGNORECASE)),
    ("REST API", re.compile(r"\brest api\b", re.IGNORECASE)),
    ("SDK", re.compile(r"\bsdk\b|pip install|dotnet add package|npm install", re.IGNORECASE)),
)
_IAC_METHODS = frozenset({"Bicep", "ARM template", "Terraform", "Azure CLI", "Azure PowerShell"})
_SERVICE_RE = re.compile(r"\b(?:Azure|Microsoft) [A-Z][\w-]*(?: [A-Z][\w-]*){0,3}")

_LINE_SIGNALS: dict[str, re.Pattern[str]] = {
    "validation": re.compile(
        r"\b(?:verify|validate|confirm that|you should see|expected output|check that|"
        r"test (?:the|your))\b",
        re.IGNORECASE,
    ),
    "cleanup": re.compile(
        r"clean[- ]?up|delete the resource group|remove (?:the )?resources|az group delete|"
        r"remove-azresourcegroup",
        re.IGNORECASE,
    ),
    "limitations": re.compile(
        r"\b(?:preview|limitations?|not supported|known issues?|unsupported|restrictions?|"
        r"quotas?)\b",
        re.IGNORECASE,
    ),
    "region_sku": re.compile(
        r"\b(?:regions?|skus?|tiers?|licen[sc]e[sd]?|licensing|available in)\b", re.IGNORECASE
    ),
    "cost": re.compile(
        r"\b(?:costs?|pricing|prices?|billing|charges?|free tier|charged)\b", re.IGNORECASE
    ),
    "permissions": re.compile(
        r"\b(?:contributor|owner|reader|roles?|rbac|permissions?)\b", re.IGNORECASE
    ),
}
_PREREQ_HEADING_RE = re.compile(
    r"^(?:prerequisites?|before you begin|requirements)\s*:?$", re.IGNORECASE
)
_RETIRED_RE = re.compile(
    r"\b(?:retired|deprecated|end of support|no longer (?:available|supported))\b",
    re.IGNORECASE,
)
_PREVIEW_RE = re.compile(r"\bpreview\b", re.IGNORECASE)
# Needing a third-party purchase or provider is something Microsoft's docs cannot make reproducible
# in a lab, so it is flagged rather than recommended.
_EXTERNAL_RE = re.compile(
    r"\b(?:third[- ]party|purchas\w+|place order)\b", re.IGNORECASE
)
_EXTERNAL_TITLE_RE = re.compile(r"\b(?:amazon|aws|google|gcp)\b", re.IGNORECASE)
EXTERNAL_MIN_LINES = 2
_WORD_RE = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


class SupportingResource(BaseModel):
    url: str
    title: str
    source_type: str
    last_updated: str | None = None
    relevance: float = 0.0
    validated: bool = False
    signals: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)


class DemoRecommendation(BaseModel):
    """Demo readiness assessment. Every field has a default so older records still load."""

    update_title: str = ""
    demo_recommendation_status: RecommendationStatus = "not_recommended"
    demo_recommendation_reason: str = ""
    demo_confidence: Confidence = "Low"
    demo_scenario: str | None = None
    customer_value: str | None = None
    expected_outcome: str | None = None
    prerequisites: list[str] = Field(default_factory=list)
    required_services: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    deployment_methods: list[str] = Field(default_factory=list)
    setup_effort: str | None = None
    demo_duration: str | None = None
    demo_complexity: Complexity | None = None
    supporting_resources: list[SupportingResource] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    cost_considerations: list[str] = Field(default_factory=list)
    cleanup_requirements: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    last_validated: str = ""
    analysis_state: Literal["complete", "unavailable"] = "complete"
    # True when some Microsoft pages failed to load, so the verdict may be missing evidence.
    incomplete: bool = False
    # Everything not listed here is quoted from retrieved Microsoft resources.
    tool_generated_fields: list[str] = Field(
        default_factory=lambda: [
            "demo_recommendation_status",
            "demo_recommendation_reason",
            "demo_confidence",
            "demo_scenario",
            "setup_effort",
            "demo_duration",
            "demo_complexity",
            "missing_information",
        ]
    )


@dataclass
class RecommendationResult:
    recommendation: DemoRecommendation
    cached: bool = False
    changed: bool = False
    previous_status: str | None = None
    notice: str | None = None


# --------------------------------------------------------------------------- #
# Sanitizing and URL handling
# --------------------------------------------------------------------------- #


def clean_text(text: str, limit: int = MAX_ITEM_CHARS) -> str:
    """Sanitize untrusted retrieved text before it is stored or displayed."""
    text = _CONTROL_RE.sub(" ", text)
    text = _MARKUP_RE.sub("", text)
    text = _SECRET_RE.sub(r"\1: [REDACTED]", _GUID_RE.sub("[REDACTED]", text))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


def canonical_url(url: str) -> str:
    """Normalize a URL so locale, fragment, query, and trailing-slash variants dedupe."""
    base, _ = urldefrag(url.strip())
    parsed = urlparse(base)
    path = re.sub(r"^/[a-z]{2}-[a-z]{2}(?=/)", "", parsed.path.casefold()).rstrip("/")
    query = parsed.query if parsed.path.rstrip("/").endswith("/updates") else ""
    return f"{(parsed.hostname or '').casefold()}{path}{'?' + query if query else ''}"


def _is_official_github_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").casefold() != "github.com":
        return False
    org = parsed.path.strip("/").split("/", 1)[0].casefold()
    return org in _OFFICIAL_GITHUB_ORGS


def is_authoritative_url(url: str) -> bool:
    return _is_official_product_url(url) or _is_official_github_url(url)


def classify_source(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    path = parsed.path.casefold()
    if host == "github.com":
        return "github"
    if host == "learn.microsoft.com":
        if "/azure/architecture" in path or "/azure/well-architected" in path:
            return "architecture"
        if "/cloud-adoption-framework" in path:
            return "architecture"
        if "/training/" in path or "/workshop" in path:
            return "lab"
        if "quickstart" in path:
            return "quickstart"
        if "tutorial" in path:
            return "tutorial"
        if "/samples/" in path or "sample" in path:
            return "sample"
        if "/how-to" in path or re.search(
            r"(?:^|-)(?:enable|create|configure|set-?up|manage|deploy|get-started|use)(?:-|$)",
            path.rsplit("/", 1)[-1],
        ):
            return "howto"
        return "documentation"
    if host == "techcommunity.microsoft.com":
        return "community_hub"
    if host == "devblogs.microsoft.com" or path.startswith("/en-us/blog"):
        return "blog"
    if host == "azure.microsoft.com" and "/updates" in path:
        return "azure_update"
    return "other"


def _stems(words: Iterable[str]) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words}


def _capability_stems(update_title: str) -> tuple[set[str], set[str]]:
    base, capability, platform = _topic_parts(update_title)
    words = _meaningful_words(capability) - _EXTRA_STOP_WORDS
    if not words:
        words = _meaningful_words(base) - _EXTRA_STOP_WORDS
    return _stems(words), _stems(_meaningful_words(platform))


def relevance_score(
    update_title: str, title: str, url: str, text: str, *, require_platform: bool = True
) -> float:
    """How directly a resource describes the update (0-1); 0 when it is not about it."""
    capability, platform = _capability_stems(update_title)
    if not capability:
        return 0.0
    head = _stems(_WORD_RE.findall(f"{title} {url}".casefold()))
    body = _stems(_WORD_RE.findall(text[:4000].casefold()))
    head_hits = len(capability & head)
    if head_hits == 0:
        return 0.0
    if require_platform and platform and not platform & (head | body):
        return 0.0
    head_ratio = head_hits / len(capability)
    body_ratio = len(capability & body) / len(capability)
    if len(capability & (head | body)) / len(capability) < 0.75:
        return 0.0  # a different feature that merely shares part of the name
    return round(0.6 * head_ratio + 0.4 * min(1.0, body_ratio), 2)


# --------------------------------------------------------------------------- #
# Page retrieval
# --------------------------------------------------------------------------- #


@dataclass
class _Page:
    url: str
    title: str
    text: str
    last_updated: date | None
    links: list[tuple[str, str]] = field(default_factory=list)


_DATE_META_RE = re.compile(
    r"<meta[^>]+(?:name|property)=[\"'](?:ms\.date|updated_at|article:modified_time|"
    r"og:updated_time)[\"'][^>]+content=[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _parse_date(value: str) -> date | None:
    value = value.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value[:10] if fmt == "%Y-%m-%d" else value, fmt).date()
        except ValueError:
            continue
    return None


class _AnchorParser(HTMLParser):
    """Collect every link; the official-host filter is applied by the caller."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.href = ""
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() == "a":
            self.href = dict(attrs).get("href") or ""
            self.text = []

    def handle_data(self, data: str) -> None:
        if self.href:
            self.text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "a" and self.href:
            url, _ = urldefrag(urljoin(self.base_url, self.href))
            self.links.append((url, re.sub(r"\s+", " ", " ".join(self.text)).strip()))
            self.href = ""


def _extract_anchors(html: str, base_url: str) -> list[tuple[str, str]]:
    parser = _AnchorParser(base_url)
    parser.feed(html)
    return parser.links


def _parse_page(url: str, html: str) -> _Page:
    dates = [d for m in _DATE_META_RE.findall(html) if (d := _parse_date(m)) is not None]
    title_match = _TITLE_RE.search(html)
    raw_title = re.sub(r"<[^>]+>", "", title_match.group(1)) if title_match else ""
    title = clean_text(re.split(r"\s+[|\u2013-]\s+Microsoft", raw_title)[0], 160) or url
    return _Page(
        url=url,
        title=title,
        text=_extract_page_text(html)[:MAX_PAGE_CHARS],
        last_updated=max(dates) if dates else None,
        links=_extract_anchors(html, url),
    )


_TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
FETCH_ATTEMPTS = 3
FETCH_RETRY_DELAY = 1.0


def _get_with_retry(
    http: httpx.Client,
    url: str,
    *,
    allowed: Callable[[str], bool],
    failures: list[str] | None = None,
    **kwargs: Any,
) -> httpx.Response | None:
    """GET with a couple of retries for throttling and transient errors.

    Dead links (404 and the like) are not retried and are not a data-quality problem. A
    transient failure that survives every retry is recorded in ``failures`` so the caller can
    tell that the result was computed from incomplete evidence.
    """
    for attempt in range(FETCH_ATTEMPTS):
        try:
            response = _get_checked(http, url, allowed=allowed, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            transient = exc.response.status_code in _TRANSIENT_STATUS
        except httpx.TransportError:
            transient = True
        except (httpx.HTTPError, ValueError):
            transient = False
        if not transient:
            return None
        if attempt + 1 < FETCH_ATTEMPTS:
            time.sleep(FETCH_RETRY_DELAY * (attempt + 1))
    log.warning("demo recommendation fetch failed after %d attempts", FETCH_ATTEMPTS)
    if failures is not None:
        failures.append(url)
    return None


def _fetch_page(
    http: httpx.Client, url: str, failures: list[str] | None = None
) -> _Page | None:
    response = _get_with_retry(http, url, allowed=is_authoritative_url, failures=failures)
    if response is None:
        return None
    final = str(response.url)
    if not is_authoritative_url(final):
        return None
    return _parse_page(final, response.text)


def _search_learn(
    http: httpx.Client, queries: list[str], failures: list[str] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    results: list[dict[str, Any]] = []
    reached = False
    for query in queries:
        response = _get_with_retry(
            http,
            SEARCH_URL,
            allowed=_is_learn_url,
            failures=failures,
            params={"search": query, "locale": "en-us", "$top": MAX_SEARCH_RESULTS},
        )
        if response is None:
            continue
        try:
            payload = response.json()
        except ValueError:
            continue
        reached = True
        found = payload.get("results", []) if isinstance(payload, dict) else []
        results.extend(r for r in found if isinstance(r, dict))
    return results, reached


# --------------------------------------------------------------------------- #
# Signal detection
# --------------------------------------------------------------------------- #


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _is_heading(line: str) -> bool:
    return len(line.split()) <= _HEADING_WORDS and not line.endswith((".", ":", ","))


def _safe_items(lines: Iterable[str], limit: int = MAX_ITEMS_PER_FIELD) -> list[str]:
    items: list[str] = []
    for line in lines:
        if _INJECTION_RE.search(line):
            continue
        cleaned = clean_text(line)
        if cleaned and cleaned not in items:
            items.append(cleaned)
        if len(items) >= limit:
            break
    return items


def _prerequisite_lines(lines: list[str]) -> list[str]:
    for index, line in enumerate(lines):
        if not _PREREQ_HEADING_RE.match(line):
            continue
        collected: list[str] = []
        for follower in lines[index + 1 : index + 12]:
            if _is_heading(follower) and collected:
                break
            if not _is_heading(follower) or not collected:
                collected.append(follower)
        return collected
    return []


@dataclass
class _Signals:
    steps: int = 0
    has_prerequisites_section: bool = False
    prerequisites: list[str] = field(default_factory=list)
    validation: list[str] = field(default_factory=list)
    cleanup: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    region_sku: list[str] = field(default_factory=list)
    cost: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    retired: bool = False
    preview: bool = False
    external: list[str] = field(default_factory=list)

    def labels(self) -> list[str]:
        mapping = (
            ("Prerequisites", self.has_prerequisites_section),
            ("Deployment steps", self.steps >= STEP_THRESHOLD),
            ("Validation", bool(self.validation)),
            ("Cleanup", bool(self.cleanup)),
            ("Limitations", bool(self.limitations)),
            ("Region/SKU/license", bool(self.region_sku)),
            ("Cost", bool(self.cost)),
            ("Infrastructure as code", bool(set(self.methods) & _IAC_METHODS)),
        )
        return [label for label, present in mapping if present]


def detect_signals(text: str) -> _Signals:
    lines = _lines(text)
    signals = _Signals()
    signals.steps = sum(1 for line in lines if _STEP_RE.match(line))
    prerequisite_lines = _prerequisite_lines(lines)
    signals.has_prerequisites_section = any(_PREREQ_HEADING_RE.match(line) for line in lines)
    signals.prerequisites = _safe_items(prerequisite_lines)
    body = [line for line in lines if len(line) <= 400]
    for name, pattern in _LINE_SIGNALS.items():
        matches = [line for line in body if pattern.search(line) and not _is_heading(line)]
        setattr(signals, name, _safe_items(matches))
    signals.methods = [name for name, pattern in _METHOD_PATTERNS if pattern.search(text)]
    services = [m.group(0) for m in _SERVICE_RE.finditer("\n".join(prerequisite_lines))]
    signals.services = list(dict.fromkeys(clean_text(s, 80) for s in services))[:8]
    head = text[:3000]
    signals.retired = bool(_RETIRED_RE.search(head))
    signals.preview = bool(_PREVIEW_RE.search(head))
    signals.external = _safe_items(line for line in body if _EXTERNAL_RE.search(line))
    return signals


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #


@dataclass
class _Candidate:
    page: _Page
    source_type: str
    relevance: float
    signals: _Signals
    flags: list[str]

    @property
    def is_announcement(self) -> bool:
        return self.source_type in _ANNOUNCEMENT_TYPES


def _effort(complexity: Complexity) -> tuple[str, str]:
    return {
        "Low": ("About 30-60 minutes", "10-15 minutes"),
        "Medium": ("About 1-3 hours", "15-25 minutes"),
        "High": ("Half a day or more", "25-40 minutes"),
    }[complexity]


def _complexity(steps: int, methods: set[str], services: int) -> Complexity:
    level = 0 if steps <= 10 else 1 if steps <= 25 else 2
    if services >= 4:
        level += 1
    if methods & {"Bicep", "ARM template", "Terraform"} and level > 0:
        level -= 1
    levels: tuple[Complexity, Complexity, Complexity] = ("Low", "Medium", "High")
    return levels[min(level, 2)]


def _first_sentence(text: str, limit: int = 300) -> str:
    cleaned = clean_text(text, 1000)
    match = re.match(r"(.+?[.!?])(?:\s|$)", cleaned)
    return clean_text(match.group(1) if match else cleaned, limit)


def _merge(candidates: list[_Candidate], name: str) -> list[str]:
    merged: list[str] = []
    for candidate in candidates:
        for item in getattr(candidate.signals, name):
            if item not in merged:
                merged.append(item)
    return merged[:MAX_ITEMS_PER_FIELD]


def _build_candidates(
    http: httpx.Client,
    update_title: str,
    slide_text: str,
    source_urls: Iterable[str],
    today: date,
) -> tuple[list[_Candidate], bool, bool]:
    failures: list[str] = []
    _, capability, _ = _topic_parts(update_title)
    queries = _build_queries(update_title, capability, slide_text)
    chosen = [queries[i] for i in (0, 1, 3) if i < len(queries)][:MAX_QUERIES]
    results, reached = _search_learn(http, chosen, failures)
    ranked = sorted(
        {str(r.get("url") or ""): r for r in results if r.get("url")}.values(),
        key=lambda r: -_result_score(update_title, r, source_context=slide_text),
    )
    urls = [u for u in source_urls if is_authoritative_url(u)]
    urls += [str(r["url"]) for r in ranked if _is_learn_url(str(r["url"]))]

    candidates: dict[str, _Candidate] = {}
    queue = list(dict.fromkeys(urls))
    linked: list[str] = []
    fetched = 0
    while queue and fetched < MAX_PAGES:
        url = queue.pop(0)
        key = canonical_url(url)
        if key in candidates:
            continue
        page = _fetch_page(http, url, failures)
        fetched += 1
        if page is None:
            continue
        reached = True
        key = canonical_url(page.url)
        if key in candidates:
            continue
        source_type = classify_source(page.url)
        score = relevance_score(update_title, page.title, page.url, page.text)
        if score < MIN_RELEVANCE:
            continue
        signals = detect_signals(page.text)
        flags: list[str] = []
        if signals.retired:
            flags.append("retired")
        if signals.preview:
            flags.append("preview")
        if page.last_updated and (today - page.last_updated).days > OUTDATED_AFTER_DAYS:
            flags.append("outdated")
        candidates[key] = _Candidate(page, source_type, score, signals, flags)
        for link_url, anchor in page.links:
            is_related_source = _is_official_github_url(link_url) or (
                is_authoritative_url(link_url)
                and classify_source(link_url) in {"community_hub", "blog"}
            )
            if is_related_source and (
                relevance_score(update_title, anchor, link_url, "", require_platform=False)
                >= MIN_RELEVANCE
            ):
                linked.append(link_url)
    for link_url in dict.fromkeys(linked):
        if fetched >= MAX_PAGES + 3:
            break
        key = canonical_url(link_url)
        if key in candidates:
            continue
        page = _fetch_page(http, link_url, failures)
        fetched += 1
        if page is None:
            continue
        key = canonical_url(page.url)
        score = relevance_score(update_title, page.title, page.url, page.text)
        if key in candidates or score < MIN_RELEVANCE:
            continue
        signals = detect_signals(page.text)
        candidates[key] = _Candidate(
            page, classify_source(page.url), score, signals,
            ["retired"] if signals.retired else [],
        )
    ordered = sorted(candidates.values(), key=lambda c: (-c.relevance, c.page.url))
    return ordered, reached, bool(failures)


def _resource(candidate: _Candidate) -> SupportingResource:
    return SupportingResource(
        url=candidate.page.url,
        title=candidate.page.title,
        source_type=candidate.source_type,
        last_updated=candidate.page.last_updated.isoformat()
        if candidate.page.last_updated
        else None,
        relevance=candidate.relevance,
        validated=True,
        signals=candidate.signals.labels(),
        flags=list(candidate.flags),
    )


_RETIREMENT_RE = re.compile(
    r"\b(retire\w*|deprecat\w+|end of (?:life|support)|sunset\w*)\b", re.IGNORECASE
)


def analyze_update(
    update_title: str,
    *,
    slide_text: str = "",
    official_description: str = "",
    official_status: str = "",
    source_urls: Iterable[str] = (),
    client: httpx.Client | None = None,
    today: date | None = None,
) -> DemoRecommendation:
    """Assess whether Microsoft guidance is sufficient to demonstrate ``update_title``."""
    today = today or date.today()
    base = DemoRecommendation(update_title=update_title, last_validated=today.isoformat())
    if _RETIREMENT_RE.search(update_title):
        return base.model_copy(
            update={
                "demo_recommendation_reason": (
                    "This is a retirement or end-of-support announcement; there is no new "
                    "capability to demonstrate."
                ),
                "tool_generated_fields": [
                    "demo_recommendation_status",
                    "demo_recommendation_reason",
                ],
            }
        )

    owns_client = client is None
    http = client or httpx.Client(timeout=HTTP_TIMEOUT, headers={"User-Agent": "TUBAssistant/1.0"})
    try:
        candidates, reached, incomplete = _build_candidates(
            http, update_title, slide_text, source_urls, today
        )
    finally:
        if owns_client:
            http.close()
    if not reached:
        return base.model_copy(
            update={
                "demo_recommendation_reason": (
                    "Microsoft resources could not be reached, so this update was not assessed. "
                    "Try again when the connection is available."
                ),
                "missing_information": ["Microsoft resources could not be retrieved."],
                "analysis_state": "unavailable",
            }
        )
    result = _classify(base, candidates, official_description, official_status)
    if incomplete:
        note = (
            "Some Microsoft pages could not be loaded, so this result may be incomplete; "
            "re-run the research to retry."
        )
        result = result.model_copy(
            update={
                "incomplete": True,
                "demo_recommendation_reason": f"{result.demo_recommendation_reason} {note}"
                if result.demo_recommendation_status != "recommended"
                else result.demo_recommendation_reason,
            }
        )
    return result


def _classify(
    base: DemoRecommendation,
    candidates: list[_Candidate],
    official_description: str,
    official_status: str,
) -> DemoRecommendation:
    resources = [_resource(c) for c in candidates]
    guidance = [c for c in candidates if c.source_type in _GUIDANCE_TYPES]
    # The demo generator builds the lab from every matched Learn page together, so combine the
    # two longest procedures rather than demanding one page that does it all.
    learn_steps = sorted(
        (
            c.signals.steps
            for c in guidance
            if _is_learn_url(c.page.url) and c.relevance >= HANDS_ON_RELEVANCE
        ),
        reverse=True,
    )
    steps = sum(learn_steps[:2])
    # A closely matching Learn page with a real procedure is hands-on guidance even when its
    # title is not literally a quickstart or tutorial.
    hands_on = [
        c
        for c in guidance
        if c.relevance >= HANDS_ON_RELEVANCE
        and (
            c.source_type in _HANDS_ON_TYPES
            or (_is_learn_url(c.page.url) and c.signals.steps >= STEP_THRESHOLD)
        )
    ]
    methods = {m for c in guidance for m in c.signals.methods}
    has_steps = steps >= STEP_THRESHOLD
    has_iac = any(
        (c.signals.methods and c.source_type in {"sample", "github"})
        or set(c.signals.methods) & (_IAC_METHODS - {"Azure CLI", "Azure PowerShell"})
        for c in hands_on
    )
    prerequisites = _merge(guidance, "prerequisites")
    has_prereqs = any(c.signals.has_prerequisites_section for c in guidance)
    validation = _merge(guidance, "validation")
    cleanup = _merge(guidance, "cleanup")
    limitations = _merge(candidates, "limitations")
    cost = _merge(candidates, "cost")
    permissions = _merge(guidance, "permissions")
    services = list(dict.fromkeys(s for c in guidance for s in c.signals.services))[:8]
    conflict = any("retired" in c.flags for c in guidance)
    outdated = bool(guidance) and all("outdated" in c.flags for c in guidance)
    is_preview = "preview" in official_status.casefold() or any(
        "preview" in c.flags for c in candidates
    )
    if is_preview and not any("preview" in item.casefold() for item in limitations):
        limitations = ["Preview capability: availability and behavior may change.", *limitations]

    missing: list[str] = []
    if not has_steps:
        missing.append("Step-by-step deployment or configuration instructions.")
    if not has_prereqs:
        missing.append("A documented prerequisites section.")
    if not validation:
        missing.append("Validation or testing guidance with an expected result.")
    if not cleanup:
        missing.append("Cleanup or resource-removal instructions.")
    if not any(c.signals.region_sku for c in guidance):
        missing.append("Supported regions, SKUs, or licenses.")
    if not (hands_on or has_iac):
        missing.append("An official quickstart, tutorial, lab, or sample.")
    external = bool(_EXTERNAL_TITLE_RE.search(base.update_title)) or any(
        len(c.signals.external) >= EXTERNAL_MIN_LINES
        for c in guidance
        if c.relevance >= HANDS_ON_RELEVANCE
    )
    if external:
        missing.append(
            "Depends on a third-party or non-Azure service that Microsoft's documentation "
            "does not explain how to set up in a lab."
        )
    if conflict:
        missing.append("Some matched documentation describes a retired or deprecated feature.")
    if outdated:
        missing.append("All matched guidance is more than two years old; confirm it is current.")

    core_gaps = [ok for ok in (has_prereqs, bool(validation)) if not ok]
    actionable = bool(hands_on) or has_iac or steps >= 2
    trustworthy = not conflict and not outdated and not external
    status: RecommendationStatus
    confidence: Confidence
    if has_steps and hands_on and not core_gaps and trustworthy:
        status, confidence = "recommended", "High"
    elif has_steps and (hands_on or has_iac) and len(core_gaps) <= 1 and trustworthy:
        status, confidence = "recommended", "Medium"
    elif guidance and actionable:
        status, confidence = "possible_with_work", "Medium" if has_steps else "Low"
    else:
        status, confidence = "not_recommended", "Low"

    complexity: Complexity | None = None
    effort = duration = None
    if status in {"recommended", "possible_with_work"}:
        complexity = _complexity(steps, methods, len(services))
        effort, duration = _effort(complexity)

    best = (hands_on or guidance)[0] if (hands_on or guidance) else None
    scenario = (
        f"Follow the Microsoft documented scenario: {best.page.title}"
        if best and actionable
        else None
    )
    value_source = official_description or next(
        (c.page.text[:600] for c in candidates if c.is_announcement), ""
    )
    customer_value = _first_sentence(value_source) if value_source else None
    found = ", ".join(sorted({r.source_type.replace("_", " ") for r in resources}))
    gap_text = "; ".join(m.rstrip(".").lower() for m in missing[:3])

    if status == "recommended":
        reason = (
            "Microsoft provides a documented quickstart, deployment steps, and validation "
            "guidance for this capability. Try demonstrating this update using the documented "
            "scenario."
            if confidence == "High"
            else "Microsoft provides documented deployment steps and a hands-on guide for this "
            f"capability; remaining gaps are manageable ({gap_text})."
        )
    elif status == "possible_with_work":
        reason = (
            f"Official Microsoft resources were found ({found}), but the guidance is incomplete: "
            f"{gap_text or 'details need CSA validation'}."
        )
    elif resources:
        reason = (
            f"Only high-level Microsoft material was found ({found}); there is not yet enough "
            "authoritative guidance to build a reliable demo. Monitor this update for new "
            "documentation."
        )
    else:
        reason = (
            "No Microsoft resources directly matching this update were found. Monitor this "
            "update for future documentation."
        )

    if status == "not_recommended":
        scenario = None
    return base.model_copy(
        update={
            "demo_recommendation_status": status,
            "demo_recommendation_reason": reason,
            "demo_confidence": confidence,
            "demo_scenario": scenario,
            "customer_value": customer_value,
            "expected_outcome": validation[0] if validation and scenario else None,
            "prerequisites": prerequisites,
            "required_services": services,
            "required_permissions": permissions,
            "deployment_methods": sorted(methods),
            "setup_effort": effort,
            "demo_duration": duration,
            "demo_complexity": complexity,
            "supporting_resources": resources,
            "limitations": limitations,
            "cost_considerations": cost,
            "cleanup_requirements": cleanup,
            "missing_information": missing,
        }
    )


# --------------------------------------------------------------------------- #
# Cache and refresh
# --------------------------------------------------------------------------- #


def _normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()


# Shared by every store instance: each request builds its own store, but they write one file.
_STORE_LOCK = threading.RLock()


class RecommendationStore:
    """Small JSON cache of recommendations keyed by normalized update title."""

    def __init__(self, path: Path, ttl: float = CACHE_TTL) -> None:
        self.path = path
        self.ttl = ttl
        self._lock = _STORE_LOCK

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            items = data.get("items", {})
            return items if isinstance(items, dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}

    def get(self, title: str) -> tuple[DemoRecommendation, float] | None:
        with self._lock:
            entry = self._read().get(_normalize_title(title))
        if not isinstance(entry, dict):
            return None
        try:
            return (
                DemoRecommendation.model_validate(entry["recommendation"]),
                float(entry["fetched_at"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def put(self, title: str, recommendation: DemoRecommendation) -> None:
        with self._lock:
            items = self._read()
            items[_normalize_title(title)] = {
                "fetched_at": time.time(),
                "recommendation": recommendation.model_dump(),
            }
            if len(items) > CACHE_MAX_ITEMS:
                oldest = sorted(items, key=lambda k: float(items[k].get("fetched_at", 0)))
                for key in oldest[: len(items) - CACHE_MAX_ITEMS]:
                    del items[key]
            tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as exc:
                log.warning("demo recommendation cache write failed: %s", type(exc).__name__)

    def is_fresh(self, fetched_at: float) -> bool:
        return time.time() - fetched_at < self.ttl


def _resource_urls(recommendation: DemoRecommendation) -> set[str]:
    return {canonical_url(r.url) for r in recommendation.supporting_resources}


def get_recommendation(
    update_title: str,
    *,
    store: RecommendationStore,
    refresh: bool = False,
    offline: bool = False,
    analyzer: Callable[..., DemoRecommendation] | None = None,
    **context: Any,
) -> RecommendationResult:
    """Return a cached recommendation, or analyze again when stale or ``refresh`` is set."""
    cached = store.get(update_title)
    if cached is not None and not refresh and (offline or store.is_fresh(cached[1])):
        return RecommendationResult(cached[0], cached=True)
    if offline:
        rec = DemoRecommendation(
            update_title=update_title,
            demo_recommendation_reason=(
                "Offline mode: Microsoft resources were not checked, so no recommendation "
                "is available."
            ),
            missing_information=["Turn off Offline mode to analyze this update."],
            last_validated=date.today().isoformat(),
            analysis_state="unavailable",
        )
        return RecommendationResult(rec)

    rec = (analyzer or analyze_update)(update_title, **context)
    previous = cached[0] if cached is not None else None
    if rec.analysis_state == "unavailable":
        if previous is not None:
            return RecommendationResult(
                previous,
                cached=True,
                notice=(
                    "Microsoft resources could not be reached; showing the result last "
                    f"validated on {previous.last_validated}."
                ),
            )
        return RecommendationResult(rec)

    # A result computed while pages were failing to load may be missing evidence, so it is shown
    # but never cached: the next run gets a fresh chance to see the full picture.
    if rec.incomplete:
        return RecommendationResult(rec)

    store.put(update_title, rec)
    result = RecommendationResult(rec)
    if previous is None:
        return result
    result.previous_status = previous.demo_recommendation_status
    notices: list[str] = []
    if previous.demo_recommendation_status != rec.demo_recommendation_status:
        result.changed = True
        notices.append(
            "Recommendation updated from "
            f"{STATUS_LABELS[previous.demo_recommendation_status]} to "
            f"{STATUS_LABELS[rec.demo_recommendation_status]}."
        )
    lost = _resource_urls(previous) - _resource_urls(rec)
    if lost:
        result.changed = True
        notices.append(
            f"{len(lost)} previously cited Microsoft resource(s) are no longer available "
            "or no longer match this update."
        )
    result.notice = " ".join(notices) or None
    return result
