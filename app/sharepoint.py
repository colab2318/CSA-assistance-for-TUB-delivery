"""Microsoft Graph client for SharePoint deck retrieval and write-back.

Scope required: Sites.Selected (granted to the configured site only).
Token is supplied by a callable so tests can inject a fake without invoking MSAL.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from .errors import SharePointError

log = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
TokenProvider = Callable[[], str]

# Match "Azure-Technical Update Briefing.pptx" / "YYYY_MM - Azure-Technical Update Briefing.pptx".
# Explicitly skip the Federal cadence deck.
_TUB_PPTX_RE = re.compile(r"Technical Update Briefing.*\.pptx$", re.IGNORECASE)
_FEDERAL_RE = re.compile(r"federal", re.IGNORECASE)
_TOC_XLSX_RE = re.compile(r"TUB[- ]?TOC.*\.xlsx$", re.IGNORECASE)


def _is_target_deck(name: str) -> bool:
    """The commercial Azure TUB deck (skip the Federal variant)."""
    return bool(_TUB_PPTX_RE.search(name)) and not _FEDERAL_RE.search(name)


@dataclass(frozen=True)
class GraphFile:
    id: str
    name: str
    last_modified: str
    download_url: str
    size: int


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


_TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}


class _TransientHTTPError(Exception):
    """Internal marker for retryable HTTP responses."""


@retry(
    retry=retry_if_exception_type((_TransientHTTPError, httpx.TransportError, httpx.TimeoutException)),
    stop=stop_after_attempt(3),
    wait=wait_exponential_jitter(initial=1, max=10),
    reraise=True,
)
def _request(method: str, url: str, token: str, **kwargs: object) -> httpx.Response:
    with httpx.Client(timeout=60.0) as client:
        resp = client.request(method, url, headers=_headers(token), **kwargs)
        if resp.status_code in _TRANSIENT_STATUS:
            log.info("Graph %s -> %d (transient, will retry)", _redact_url(url), resp.status_code)
            raise _TransientHTTPError(str(resp.status_code))
        if resp.status_code >= 400:
            # Surface Graph's error message (e.g. "Tenant does not have a SPO license.")
            # so the operator can act on it instead of staring at a bare HTTP code.
            detail = ""
            try:
                body = resp.json()
                err = body.get("error") if isinstance(body, dict) else None
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("code") or "")[:300]
            except Exception:  # noqa: BLE001
                detail = (resp.text or "")[:300]
            log.warning("Graph %s -> %d %s", _redact_url(url), resp.status_code, detail)
            suffix = f": {detail}" if detail else ""
            raise SharePointError(f"Graph {method} failed: {resp.status_code}{suffix}")
        return resp


def _redact_url(url: str) -> str:
    return url.split("?", 1)[0]


class SharePointClient:
    def __init__(
        self,
        site_id: str,
        token_provider: TokenProvider,
        library: str | None = None,
    ) -> None:
        if not site_id:
            raise SharePointError("site_id is required")
        self._site_id_input = site_id
        self._site_id_resolved: str | None = None
        self._token = token_provider
        self._library = library
        self._drive_id: str | None = None

    def _site_id(self) -> str:
        """Resolve the site path (e.g. 'host:/teams/X:') to a Graph site GUID.

        Graph endpoints like `/sites/{id}/drives` reject the path-with-colons
        form and return 400. We must resolve to the canonical site id first.
        Already-resolved IDs (no colon) are returned as-is.
        """
        if self._site_id_resolved is not None:
            return self._site_id_resolved
        raw = self._site_id_input
        if ":" not in raw:
            self._site_id_resolved = raw
            return raw
        path = raw.rstrip(":")
        url = f"{GRAPH_BASE}/sites/{path}"
        try:
            resp = _request("GET", url, self._token())
            data = resp.json()
        except SharePointError:
            raise
        except Exception as e:
            raise SharePointError(
                f"failed to resolve SharePoint site id ({type(e).__name__}: {e})"
            ) from e
        sid = data.get("id")
        if not sid:
            raise SharePointError(f"site lookup returned no id for {raw!r}")
        self._site_id_resolved = sid
        return sid

    def _drive_segment(self) -> str:
        """Return the URL segment for the target drive (default or named library)."""
        if not self._library:
            return "drive"
        if self._drive_id is None:
            url = f"{GRAPH_BASE}/sites/{self._site_id()}/drives"
            try:
                resp = _request("GET", url, self._token())
                drives = resp.json().get("value", [])
            except SharePointError:
                raise
            except Exception as e:
                raise SharePointError("failed to list site drives") from e
            target = self._library.strip().lower()
            match = next((d for d in drives if d.get("name", "").lower() == target), None)
            if match is None:
                names = ", ".join(d.get("name", "?") for d in drives)
                raise SharePointError(f"library {self._library!r} not found; available: {names}")
            self._drive_id = match["id"]
        return f"drives/{self._drive_id}"

    def list_folder(self, folder_path: str) -> list[GraphFile]:
        """List children of a folder under the configured drive."""
        encoded = folder_path.strip("/")
        url = f"{GRAPH_BASE}/sites/{self._site_id()}/{self._drive_segment()}/root:/{encoded}:/children"
        try:
            resp = _request("GET", url, self._token())
            items = resp.json().get("value", [])
        except SharePointError:
            raise
        except Exception as e:
            raise SharePointError("failed to list SharePoint folder") from e
        out: list[GraphFile] = []
        for item in items:
            if "file" not in item:
                continue
            out.append(
                GraphFile(
                    id=item["id"],
                    name=item["name"],
                    last_modified=item.get("lastModifiedDateTime", ""),
                    download_url=item.get("@microsoft.graph.downloadUrl", ""),
                    size=int(item.get("size", 0)),
                )
            )
        return out

    def latest_deck(self, folder_path: str) -> GraphFile:
        """Return the newest commercial Azure *Technical Update Briefing*.pptx in the folder.

        Skips any file whose name contains 'Federal'.
        """
        candidates = [f for f in self.list_folder(folder_path) if _is_target_deck(f.name)]
        if not candidates:
            raise SharePointError(
                "no commercial Azure-Technical Update Briefing .pptx found in folder "
                "(Federal variants are excluded)"
            )
        return max(candidates, key=lambda f: f.last_modified)

    def matching_toc(self, folder_path: str) -> GraphFile | None:
        """Return the matching TUB-TOC.xlsx if present; else None."""
        for f in self.list_folder(folder_path):
            if _TOC_XLSX_RE.search(f.name):
                return f
        return None

    def download(self, file: GraphFile, dest: Path) -> Path:
        """Download a Graph file to disk. Returns the local path."""
        if not file.download_url:
            raise SharePointError(f"file {file.name!r} has no download URL")
        try:
            with httpx.Client(timeout=120.0) as client:
                # downloadUrl is pre-authenticated; do NOT add Authorization header.
                with client.stream("GET", file.download_url) as resp:
                    resp.raise_for_status()
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("wb") as out:
                        for chunk in resp.iter_bytes(chunk_size=64 * 1024):
                            out.write(chunk)
        except httpx.HTTPError as e:
            raise SharePointError(f"failed to download {file.name}") from e
        log.info("downloaded file size_bytes=%d", file.size)
        return dest

    def upload(self, folder_path: str, local_path: Path) -> str:
        """Simple PUT upload (≤ 4 MB safe; larger files: implement upload session later).

        Returns the SharePoint webUrl of the uploaded file.
        """
        encoded = f"{folder_path.strip('/')}/{local_path.name}"
        url = f"{GRAPH_BASE}/sites/{self._site_id()}/{self._drive_segment()}/root:/{encoded}:/content"
        data = local_path.read_bytes()
        try:
            with httpx.Client(timeout=120.0) as client:
                resp = client.put(
                    url,
                    headers={**_headers(self._token()),
                             "Content-Type": "application/octet-stream"},
                    content=data,
                )
                resp.raise_for_status()
                return str(resp.json().get("webUrl", ""))
        except httpx.HTTPError as e:
            raise SharePointError(f"upload failed for {local_path.name}") from e
