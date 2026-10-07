"""Retrieve current Microsoft Learn evidence for demo lab walkthroughs."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from html.parser import HTMLParser
from typing import ClassVar
from urllib.parse import urldefrag, urljoin, urlparse

import httpx

log = logging.getLogger(__name__)

SEARCH_URL = "https://learn.microsoft.com/api/search"
MAX_RESULTS = 12
MAX_PAGE_CHARS = 18000
MAX_CONTEXT_CHARS = 70000
MAX_LINKED_PAGES = 8
MAX_SEED_PAGES = 16

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOP_WORDS = {
    "and",
    "available",
    "azure",
    "for",
    "generally",
    "in",
    "microsoft",
    "preview",
    "public",
    "the",
    "with",
}
_ACTION_WORDS = {
    "configure",
    "create",
    "delete",
    "deploy",
    "manage",
    "portal",
    "quickstart",
    "setup",
    "tutorial",
    "use",
}
# Microsoft-controlled hosts whose pages may be cited as official product evidence. Only a
# single label is trusted under azure.com (e.g. portal.<domain>): deeper names such as
# <vm>.<region>.cloudapp.azure.com or <resource>.openai.azure.com can be created by anyone.
_OFFICIAL_DOMAIN_SUFFIX = "microsoft.com"
_OFFICIAL_SINGLE_LABEL_DOMAIN = "azure.com"
_MAX_REDIRECTS = 5
_NON_DOCUMENT_EXTENSIONS = (
    ".gif",
    ".jpeg",
    ".jpg",
    ".pdf",
    ".png",
    ".svg",
    ".webp",
)


class _LearnPageParser(HTMLParser):
    _BLOCK_TAGS: ClassVar[set[str]] = {
        "article",
        "blockquote",
        "br",
        "code",
        "dd",
        "div",
        "dl",
        "dt",
        "h1",
        "h2",
        "h3",
        "h4",
        "li",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
    _SKIP_TAGS: ClassVar[set[str]] = {
        "footer",
        "header",
        "nav",
        "script",
        "style",
        "svg",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_main = False
        self.main_depth = 0
        self.skip_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.casefold()
        if not self.in_main:
            if tag == "main":
                self.in_main = True
                self.main_depth = 1
            return
        self.main_depth += 1
        if tag in self._SKIP_TAGS:
            self.skip_depth += 1
        if self.skip_depth == 0 and tag in self._BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.casefold()
        if not self.in_main:
            return
        if self.skip_depth > 0 and tag in self._SKIP_TAGS:
            self.skip_depth -= 1
        if self.skip_depth == 0 and tag in self._BLOCK_TAGS:
            self.parts.append("\n")
        self.main_depth -= 1
        if self.main_depth == 0:
            self.in_main = False

    def handle_data(self, data: str) -> None:
        if self.in_main and self.skip_depth == 0:
            text = re.sub(r"\s+", " ", data).strip()
            if text:
                self.parts.append(text + " ")

    def text(self) -> str:
        raw = "".join(self.parts)
        lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


class _LearnLinkParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.current_href = ""
        self.current_text: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() != "a":
            return
        values = dict(attrs)
        self.current_href = values.get("href") or ""
        self.current_text = []

    def handle_data(self, data: str) -> None:
        if self.current_href:
            self.current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() != "a" or not self.current_href:
            return
        url, _ = urldefrag(urljoin(self.base_url, self.current_href))
        text = re.sub(r"\s+", " ", " ".join(self.current_text)).strip()
        if _is_official_product_url(url):
            self.links.append((url, text))
        self.current_href = ""
        self.current_text = []


def _is_learn_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "learn.microsoft.com"
        and not parsed.path.casefold().endswith(_NON_DOCUMENT_EXTENSIONS)
    )


def _is_official_product_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme != "https" or parsed.port not in (None, 443):
        return False
    if host == _OFFICIAL_DOMAIN_SUFFIX or host.endswith(f".{_OFFICIAL_DOMAIN_SUFFIX}"):
        return True
    label, _, parent = host.partition(".")
    return parent == _OFFICIAL_SINGLE_LABEL_DOMAIN and bool(label)


def _get_checked(
    http: httpx.Client,
    url: str,
    *,
    allowed: Callable[[str], bool],
    **kwargs: object,
) -> httpx.Response:
    """GET following redirects manually so no hop outside ``allowed`` is ever requested."""
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        if not allowed(current):
            raise httpx.HTTPError(f"blocked non-official URL: {urlparse(current).hostname}")
        response = http.get(current, follow_redirects=False, **kwargs)  # type: ignore[arg-type]
        if not response.is_redirect:
            return response
        location = response.headers.get("location", "")
        current, _ = urldefrag(urljoin(str(response.url), location))
        kwargs.pop("params", None)
    raise httpx.HTTPError("too many redirects")


def _extract_page_text(html: str) -> str:
    parser = _LearnPageParser()
    parser.feed(html)
    return parser.text()


def _extract_links(html: str, base_url: str) -> list[tuple[str, str]]:
    parser = _LearnLinkParser(base_url)
    parser.feed(html)
    return parser.links


def _topic_parts(update_title: str) -> tuple[str, str, str]:
    base_title = re.sub(
        r"^(?:announcing|generally available|general availability|public preview)\s*:\s*",
        "",
        update_title,
        flags=re.IGNORECASE,
    ).strip()
    platform_match = re.search(
        r"\s+(?:in|on)\s+((?:Azure|Microsoft)\s+.+)$",
        base_title,
        re.IGNORECASE,
    )
    if platform_match is None:
        return base_title, base_title, ""
    platform = platform_match.group(1).strip()
    capability = base_title[: platform_match.start()].strip()
    return base_title, capability or base_title, platform


def _meaningful_words(text: str) -> set[str]:
    return {
        word
        for word in _WORD_RE.findall(text.casefold())
        if len(word) >= 3 and word not in _STOP_WORDS
    }


def _link_score(
    update_title: str,
    url: str,
    anchor: str,
    *,
    source_context: str = "",
) -> int:
    _, capability, platform = _topic_parts(update_title)
    capability_words = _meaningful_words(capability)
    context_words = _meaningful_words(source_context[:2000]) - capability_words
    platform_words = _meaningful_words(platform)
    blob_words = set(_WORD_RE.findall(f"{url} {anchor}".casefold()))
    score = (
        8 * len(capability_words & blob_words)
        + 2 * len(context_words & blob_words)
        + 6 * len(platform_words & blob_words)
        + 2 * len(_ACTION_WORDS & blob_words)
    )
    lowered = f"{url} {anchor}".casefold()
    if re.search(r"\b(?:how to|quickstart|tutorial|use the)\b", anchor, re.IGNORECASE):
        score += 8
    if any(term in lowered for term in ("overview", "transparency-note", "copyright")):
        score -= 10
    if any(
        term in lowered
        for term in (
            "/credentials/",
            "/release-notes/",
            "study guide",
            "study-guide",
        )
    ):
        score -= 45
    if (
        platform_words
        and not platform_words.intersection(blob_words)
        and urlparse(url).path.casefold().startswith("/en-us/azure/")
    ):
        score -= 25
    if re.search(r"/(?:how-to|quickstart|tutorials?|query-|create-)", lowered):
        score += 10
    return score


def _result_score(
    update_title: str,
    result: dict,
    *,
    source_context: str = "",
) -> int:
    return (
        _link_score(
            update_title,
            str(result.get("url") or ""),
            str(result.get("title") or ""),
            source_context=source_context,
        )
        + int(result.get("_toc_priority") or 0)
    )


def _procedure_score(text: str) -> int:
    action_lines = sum(
        1
        for line in text.splitlines()
        if re.match(
            r"^(?:assign|click|configure|create|enter|go to|open|review|run|search|select|"
            r"set|sign in|type|upload|verify|wait)\b",
            line,
            re.IGNORECASE,
        )
    )
    section_hits = sum(
        1
        for term in (
            "requirements",
            "prerequisites",
            "troubleshoot",
            "cleanup",
            "expected output",
            "use the portal",
        )
        if term in text.casefold()
    )
    return min(action_lines, 20) * 2 + section_hits * 3


def _content_relevance_score(
    update_title: str,
    source_context: str,
    text: str,
) -> int:
    _, capability, platform = _topic_parts(update_title)
    words = set(_WORD_RE.findall(text.casefold()))
    return (
        6 * len(_meaningful_words(capability) & words)
        + 3 * len(_meaningful_words(platform) & words)
        + len(_meaningful_words(source_context[:2000]) & words)
    )


def _has_topic_or_platform_evidence(
    update_title: str,
    source_context: str,
    source: str,
    section: str,
) -> bool:
    _, capability, platform = _topic_parts(update_title)
    words = set(_WORD_RE.findall(f"{source} {section}".casefold()))
    platform_hits = _meaningful_words(platform) & words
    capability_hits = _meaningful_words(capability) & words
    if not _meaningful_words(platform):
        return bool(
            capability_hits
            or _link_score(
                update_title,
                source,
                section.splitlines()[0],
                source_context=source_context,
            )
            > 0
        )
    setup_identity = f"{source} {section.splitlines()[0]}".casefold()
    is_setup_page = any(
        term in setup_identity
        for term in (
            "authentication",
            "get started",
            "get-started",
            "permissions",
            "prerequisites",
            "pricing",
            "quickstart",
            "region",
        )
    ) or bool(re.search(r"\b(?:create|deploy)\b", setup_identity))
    return bool(len(capability_hits) >= 2 or (platform_hits and is_setup_page))


def _is_relevant_link(
    update_title: str,
    source_context: str,
    url: str,
    anchor: str,
) -> bool:
    _, capability, platform = _topic_parts(update_title)
    blob = f"{url} {anchor}".casefold()
    platform_words = _meaningful_words(platform)
    topic_words = _meaningful_words(f"{capability} {source_context[:2000]}") - platform_words
    blob_words = set(_WORD_RE.findall(blob))
    if topic_words & blob_words:
        return True
    return any(
        term in blob
        for term in (
            "authentication",
            "cleanup",
            "create-",
            "feature-region",
            "get-started",
            "permissions",
            "prerequisites",
            "pricing",
            "quickstart",
            "troubleshoot",
        )
    )


def _build_queries(
    update_title: str,
    capability: str,
    source_context: str,
) -> list[str]:
    service_specific_title, _, platform = _topic_parts(update_title)
    subject = f"{capability} {platform}".strip()
    slug = re.sub(r"[^a-z0-9]+", "-", subject.casefold()).strip("-")
    queries = [
        service_specific_title,
        subject,
        slug,
        f"{subject} how to use quickstart",
        f"{subject} prerequisites permissions regions",
        f"{subject} portal walkthrough sample",
        f"{platform or service_specific_title} create resource Azure portal",
        f"{subject} validate troubleshoot cleanup pricing",
    ]
    return list(dict.fromkeys(query for query in queries if query.strip()))


def _toc_urls(page_url: str) -> list[str]:
    parsed = urlparse(page_url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 3 or parts[1] != "azure":
        return []
    urls: list[str] = []
    for end in range(max(len(parts) - 1, 3), 2, -1):
        path = "/" + "/".join(parts[:end]) + "/toc.json"
        urls.append(f"https://learn.microsoft.com{path}")
    return urls


def _walk_toc(items: object, base_url: str) -> list[dict[str, str]]:
    if not isinstance(items, list):
        return []
    results: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("toc_title") or item.get("name") or "").strip()
        href = str(item.get("href") or "").strip()
        if title and href:
            url, _ = urldefrag(urljoin(base_url, href))
            if _is_learn_url(url):
                results.append({"title": title, "url": url, "description": ""})
        results.extend(_walk_toc(item.get("children"), base_url))
    return results


def _toc_result_score(
    update_title: str,
    source_context: str,
    result: dict[str, str],
) -> int:
    _, capability, platform = _topic_parts(update_title)
    blob_words = set(
        _WORD_RE.findall(f"{result.get('title', '')} {result.get('url', '')}".casefold())
    )
    score = (
        10 * len(_meaningful_words(capability) & blob_words)
        + 4 * len(_meaningful_words(platform) & blob_words)
        + 2 * len(_meaningful_words(source_context[:2000]) & blob_words)
        + 3 * len(_ACTION_WORDS & blob_words)
    )
    lowered = f"{result.get('title', '')} {result.get('url', '')}".casefold()
    if any(term in lowered for term in ("release-notes", "study guide", "certification")):
        score -= 30
    return score


def _select_toc_results(
    update_title: str,
    source_context: str,
    candidates: list[dict[str, str]],
) -> list[dict[str, str]]:
    ranked = sorted(
        candidates,
        key=lambda result: (
            -_toc_result_score(update_title, source_context, result),
            result["url"],
        ),
    )
    selected = [result for result in ranked if _toc_result_score(
        update_title, source_context, result
    ) > 0][:5]
    category_patterns = (
        r"\b(?:quickstart|get started)\b",
        r"\b(?:create|deploy)\b",
        r"\b(?:availability|region|supported)\b",
        r"\b(?:authentication|permissions|roles)\b",
        r"\b(?:cost|pricing)\b",
    )
    selected_urls = {result["url"] for result in selected}
    for pattern in category_patterns:
        match = next(
            (
                result
                for result in ranked
                if result["url"] not in selected_urls
                and re.search(
                    pattern,
                    f"{result['title']} {result['url']}",
                    re.IGNORECASE,
                )
            ),
            None,
        )
        if match is not None:
            categorized = dict(match)
            categorized["_setup_category"] = "1"
            selected.append(categorized)
            selected_urls.add(categorized["url"])
    return selected[:12]


def _discover_toc_results(
    http: httpx.Client,
    update_title: str,
    source_context: str,
    search_results: list[dict],
) -> list[dict[str, str]]:
    _, _, platform = _topic_parts(update_title)
    platform_words = _meaningful_words(platform)
    ranked_seeds = sorted(
        search_results,
        key=lambda result: -_result_score(
            update_title,
            result,
            source_context=source_context,
        ),
    )
    attempted: set[str] = set()
    for result in ranked_seeds:
        blob_words = set(
            _WORD_RE.findall(
                f"{result.get('title', '')} {result.get('url', '')}".casefold()
            )
        )
        if platform_words and not platform_words.intersection(blob_words):
            continue
        for toc_url in _toc_urls(str(result.get("url") or "")):
            if toc_url in attempted:
                continue
            attempted.add(toc_url)
            try:
                response = _get_checked(http, toc_url, allowed=_is_learn_url)
                response.raise_for_status()
                payload = response.json()
            except (httpx.HTTPError, ValueError, TypeError):
                continue
            candidates = _walk_toc(payload.get("items"), toc_url)
            if candidates:
                selected = _select_toc_results(
                    update_title,
                    source_context,
                    candidates,
                )
                for index, result in enumerate(selected):
                    result["_toc_priority"] = str(
                        25
                        if result.get("_setup_category") == "1"
                        else max(30, 60 - index * 3)
                    )
                return selected
    return []


def _with_official_product_links(
    page_text: str,
    links: list[tuple[str, str]],
) -> str:
    external = [
        f"{anchor or 'Product portal'}: {url}"
        for url, anchor in links
        if _is_official_product_url(url) and not _is_learn_url(url)
    ]
    if not external:
        return page_text
    return f"{page_text}\nOFFICIAL PRODUCT LINKS:\n" + "\n".join(dict.fromkeys(external))


def fetch_official_source_documentation(
    urls: list[str],
    *,
    client: httpx.Client | None = None,
    max_context_chars: int = 18000,
) -> tuple[str, list[str]]:
    """Fetch current text from official URLs embedded in the PPTX or TOC."""
    owns_client = client is None
    http = client or httpx.Client(
        timeout=20.0,
        headers={"User-Agent": "TUBAssistant/1.0"},
    )
    sections: list[str] = []
    sources: list[str] = []
    try:
        for url in dict.fromkeys(urls):
            if not _is_official_product_url(url):
                continue
            try:
                response = _get_checked(http, url, allowed=_is_official_product_url)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning(
                    "embedded official source fetch failed for %s: %s",
                    url,
                    type(exc).__name__,
                )
                continue
            final_url = str(response.url)
            if not _is_official_product_url(final_url):
                continue
            text = _extract_page_text(response.text)[:MAX_PAGE_CHARS]
            if not text:
                continue
            section = (
                "OFFICIAL SOURCE FROM INPUT PPTX/TOC\n"
                f"URL: {final_url}\n{text}"
            )
            remaining = max_context_chars - len("\n\n".join(sections))
            if remaining <= 0:
                break
            sections.append(section[:remaining])
            sources.append(final_url)
            if len(section) > remaining:
                break
    finally:
        if owns_client:
            http.close()
    return "\n\n".join(sections), sources


def fetch_demo_documentation(
    update_title: str,
    *,
    source_context: str = "",
    client: httpx.Client | None = None,
) -> tuple[str, list[str]]:
    """Return official Learn excerpts and URLs relevant to a demo lab."""
    _, capability, _ = _topic_parts(update_title)
    capability = re.sub(
        r"\b(?:prepared\s+)?sample\b",
        "",
        capability,
        flags=re.IGNORECASE,
    )
    capability = re.sub(r"\s+", " ", capability).strip()
    queries = _build_queries(update_title, capability, source_context)
    owns_client = client is None
    http = client or httpx.Client(
        timeout=20.0,
        headers={"User-Agent": "TUBAssistant/1.0"},
    )
    try:
        results: list[dict] = []
        seen_result_urls: set[str] = set()
        results_by_url: dict[str, dict] = {}
        for query in queries:
            try:
                response = _get_checked(
                    http,
                    SEARCH_URL,
                    allowed=_is_learn_url,
                    params={"search": query, "locale": "en-us", "$top": MAX_RESULTS},
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning(
                    "Microsoft Learn query failed for %r: %s",
                    query,
                    type(exc).__name__,
                )
                continue
            for result in response.json().get("results", []):
                url = str(result.get("url") or "")
                if not url or url in seen_result_urls:
                    continue
                seen_result_urls.add(url)
                normalized = dict(result)
                results.append(normalized)
                results_by_url[url] = normalized
        for result in _discover_toc_results(
            http,
            update_title,
            source_context,
            results,
        ):
            url = result["url"]
            if url in seen_result_urls:
                existing = results_by_url[url]
                existing["_toc_priority"] = str(
                    max(
                        int(existing.get("_toc_priority") or 0),
                        int(result.get("_toc_priority") or 0),
                    )
                )
                continue
            seen_result_urls.add(url)
            results.append(result)
            results_by_url[url] = result
        results.sort(
            key=lambda result: -_result_score(
                update_title,
                result,
                source_context=source_context,
            )
        )
        results = results[:MAX_SEED_PAGES]
        seed_priorities = {
            str(result.get("url") or ""): int(result.get("_toc_priority") or 0)
            for result in results
        }
        seed_sections: list[str] = []
        seed_sources: list[str] = []
        linked_candidates: dict[str, tuple[int, str]] = {}
        for result in results:
            url = str(result.get("url") or "")
            if not _is_learn_url(url):
                continue
            title = str(result.get("title") or "Microsoft Learn")
            description = str(result.get("description") or "").strip()
            page_text = ""
            try:
                page = _get_checked(http, url, allowed=_is_learn_url)
                page.raise_for_status()
                if _is_learn_url(str(page.url)):
                    links = _extract_links(page.text, str(page.url))
                    page_text = _with_official_product_links(
                        _extract_page_text(page.text),
                        links,
                    )[:MAX_PAGE_CHARS]
                    for linked_url, anchor in links:
                        if not _is_learn_url(linked_url):
                            continue
                        if not _is_relevant_link(
                            update_title,
                            source_context,
                            linked_url,
                            anchor,
                        ):
                            continue
                        score = _link_score(
                            update_title,
                            linked_url,
                            anchor,
                            source_context=source_context,
                        )
                        if score <= 0 or linked_url == url:
                            continue
                        prior = linked_candidates.get(linked_url)
                        if prior is None or score > prior[0]:
                            linked_candidates[linked_url] = (score, anchor)
            except httpx.HTTPError as exc:
                log.warning("Microsoft Learn page fetch failed: %s", type(exc).__name__)
            evidence = page_text or description
            if not evidence:
                continue
            seed_sources.append(url)
            seed_sections.append(
                f"OFFICIAL MICROSOFT LEARN: {title}\nURL: {url}\n{evidence}"
            )

        linked_sections: list[str] = []
        linked_sources: list[str] = []
        fetched_urls = set(seed_sources)
        while linked_candidates and len(linked_sources) < MAX_LINKED_PAGES:
            url, (_, anchor) = min(
                linked_candidates.items(),
                key=lambda item: (-item[1][0], item[0]),
            )
            del linked_candidates[url]
            if url in fetched_urls:
                continue
            try:
                page = _get_checked(http, url, allowed=_is_learn_url)
                page.raise_for_status()
                if not _is_learn_url(str(page.url)):
                    continue
                fetched_urls.add(url)
                links = _extract_links(page.text, str(page.url))
                page_text = _with_official_product_links(
                    _extract_page_text(page.text),
                    links,
                )[:MAX_PAGE_CHARS]
                if not page_text:
                    continue
                linked_sources.append(url)
                linked_sections.append(
                    f"OFFICIAL MICROSOFT LEARN: {anchor or url}\n"
                    f"URL: {url}\n{page_text}"
                )
                for child_url, child_anchor in links:
                    if not _is_learn_url(child_url):
                        continue
                    if not _is_relevant_link(
                        update_title,
                        source_context,
                        child_url,
                        child_anchor,
                    ):
                        continue
                    if child_url in fetched_urls:
                        continue
                    score = _link_score(
                        update_title,
                        child_url,
                        child_anchor,
                        source_context=source_context,
                    )
                    if score <= 0:
                        continue
                    prior = linked_candidates.get(child_url)
                    if prior is None or score > prior[0]:
                        linked_candidates[child_url] = (score, child_anchor)
            except httpx.HTTPError as exc:
                log.warning("linked Microsoft Learn fetch failed: %s", type(exc).__name__)

        ranked_sections = [
            (
                _link_score(
                    update_title,
                    source,
                    section.splitlines()[0],
                    source_context=source_context,
                )
                + _procedure_score(section)
                + _content_relevance_score(update_title, source_context, section)
                + seed_priorities.get(source, 0),
                source,
                section,
            )
            for source, section in zip(
                seed_sources + linked_sources,
                seed_sections + linked_sections,
                strict=True,
            )
        ]
        ranked_sections.sort(key=lambda item: (-item[0], item[1]))
        sections: list[str] = []
        sources: list[str] = []
        context_size = 0
        for _, source, section in ranked_sections:
            if source in sources:
                continue
            if not _has_topic_or_platform_evidence(
                update_title,
                source_context,
                source,
                section,
            ):
                continue
            separator_size = 2 if sections else 0
            remaining = MAX_CONTEXT_CHARS - context_size - separator_size
            if remaining <= 0:
                break
            sources.append(source)
            selected = section[:remaining]
            sections.append(selected)
            context_size += separator_size + len(selected)
            if len(selected) < len(section):
                break
        return "\n\n".join(sections), sources
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        log.warning("Microsoft Learn search failed: %s", type(exc).__name__)
        return "", []
    finally:
        if owns_client:
            http.close()
