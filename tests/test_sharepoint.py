from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from app.errors import SharePointError
from app.sharepoint import SharePointClient

SITE = "contoso.sharepoint.com,siteguid,webguid"
FOLDER = "Some/Folder"
BASE = f"https://graph.microsoft.com/v1.0/sites/{SITE}/drive/root:/{FOLDER}:/children"


def _file(name: str, mod: str, dl: str = "https://dl.example/file", size: int = 100) -> dict:
    return {
        "id": name,
        "name": name,
        "lastModifiedDateTime": mod,
        "@microsoft.graph.downloadUrl": dl,
        "size": size,
        "file": {},
    }


@respx.mock
def test_latest_deck_picks_newest() -> None:
    respx.get(BASE).respond(
        200,
        json={"value": [
            _file("2026_03 - Azure-Technical Update Briefing.pptx", "2026-03-01T00:00:00Z"),
            _file("2026_05 - Azure-Technical Update Briefing.pptx", "2026-05-01T00:00:00Z"),
            _file("Other.pptx", "2026-06-01T00:00:00Z"),  # excluded by name filter
        ]},
    )
    sp = SharePointClient(SITE, token_provider=lambda: "fake-token")
    latest = sp.latest_deck(FOLDER)
    assert latest.name.startswith("2026_05")


@respx.mock
def test_latest_deck_none_raises() -> None:
    respx.get(BASE).respond(200, json={"value": []})
    sp = SharePointClient(SITE, token_provider=lambda: "fake-token")
    with pytest.raises(SharePointError):
        sp.latest_deck(FOLDER)


@respx.mock
def test_matching_toc_returns_xlsx_or_none() -> None:
    respx.get(BASE).respond(
        200,
        json={"value": [
            _file("2026_05 - Azure-TUB-TOC.xlsx", "2026-05-01T00:00:00Z"),
            _file("2026_05 - Azure-Technical Update Briefing.pptx", "2026-05-01T00:00:00Z"),
        ]},
    )
    sp = SharePointClient(SITE, token_provider=lambda: "fake-token")
    toc = sp.matching_toc(FOLDER)
    assert toc is not None and toc.name.endswith(".xlsx")


@respx.mock
def test_download_writes_file(tmp_path: Path) -> None:
    respx.get(BASE).respond(
        200, json={"value": [_file("2026_05 - Azure-Technical Update Briefing.pptx",
                                   "2026-05-01T00:00:00Z", dl="https://dl.example/deck")]},
    )
    respx.get("https://dl.example/deck").respond(200, content=b"PPTX-BYTES")
    sp = SharePointClient(SITE, token_provider=lambda: "fake-token")
    deck = sp.latest_deck(FOLDER)
    out = sp.download(deck, tmp_path / "deck.pptx")
    assert out.read_bytes() == b"PPTX-BYTES"


@respx.mock
def test_non_transient_error_raises_immediately() -> None:
    respx.get(BASE).respond(403, json={"error": {"code": "accessDenied"}})
    sp = SharePointClient(SITE, token_provider=lambda: "fake-token")
    with pytest.raises(SharePointError):
        sp.list_folder(FOLDER)


@respx.mock
def test_transient_then_success_retries() -> None:
    route = respx.get(BASE)
    route.side_effect = [
        httpx.Response(503, json={"error": "transient"}),
        httpx.Response(200, json={"value": []}),
    ]
    sp = SharePointClient(SITE, token_provider=lambda: "fake-token")
    out = sp.list_folder(FOLDER)
    assert out == []


@respx.mock
def test_token_in_request_header_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    secret = "super-secret-bearer-token-xyz"  # noqa: S105
    respx.get(BASE).respond(200, json={"value": []})
    sp = SharePointClient(SITE, token_provider=lambda: secret)
    sp.list_folder(FOLDER)
    assert all(secret not in rec.getMessage() for rec in caplog.records)
