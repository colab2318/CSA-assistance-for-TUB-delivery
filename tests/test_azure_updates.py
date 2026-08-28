"""Unit tests for app.azure_updates."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app import azure_updates
from app.azure_updates import (
    AzureUpdate,
    UpdatesIndex,
    fetch_azure_updates,
    format_for_prompt,
)


def _raw(title: str, *, id_: str = "1", desc: str = "<p>hello world</p>",
         status: str = "nowAvailable", ga: str = "2026-04-01") -> dict:
    return {
        "id": id_,
        "title": title,
        "description": desc,
        "status": status,
        "generalAvailabilityDate": ga,
    }


# --------------------------------------------------------------------------- #
# Fetch + cache
# --------------------------------------------------------------------------- #


def test_fetch_uses_fresh_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "az.json"
    cache.write_text(json.dumps({
        "fetched_at": time.time(),
        "items": [_raw("Cached entry")],
    }))

    def _no_network() -> list[dict]:
        raise AssertionError("must not hit network when cache is fresh")
    monkeypatch.setattr(azure_updates, "_fetch_all_raw", _no_network)

    out = fetch_azure_updates(cache_path=cache)
    assert len(out) == 1
    assert out[0].title == "Cached entry"


def test_fetch_refreshes_when_cache_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "az.json"
    cache.write_text(json.dumps({
        "fetched_at": 0.0,  # very old
        "items": [_raw("Stale")],
    }))
    monkeypatch.setattr(
        azure_updates, "_fetch_all_raw",
        lambda: [_raw("Fresh", id_="42")],
    )
    out = fetch_azure_updates(cache_path=cache)
    assert [u.title for u in out] == ["Fresh"]
    # Cache file should now hold the fresh items
    on_disk = json.loads(cache.read_text())
    assert on_disk["items"][0]["id"] == "42"


def test_fetch_falls_back_to_stale_on_network_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "az.json"
    cache.write_text(json.dumps({
        "fetched_at": 0.0,
        "items": [_raw("Old but usable")],
    }))

    def _boom() -> list[dict]:
        raise RuntimeError("network down")
    monkeypatch.setattr(azure_updates, "_fetch_all_raw", _boom)
    out = fetch_azure_updates(cache_path=cache)
    assert [u.title for u in out] == ["Old but usable"]


def test_fetch_returns_empty_when_no_cache_and_network_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "az.json"

    def _boom() -> list[dict]:
        raise RuntimeError("network down")
    monkeypatch.setattr(azure_updates, "_fetch_all_raw", _boom)
    assert fetch_azure_updates(cache_path=cache) == []


# --------------------------------------------------------------------------- #
# HTML stripping & coercion
# --------------------------------------------------------------------------- #


def test_strip_html_removes_tags_and_collapses_whitespace() -> None:
    s = azure_updates._strip_html("<p>Hello&nbsp;<b>world</b></p>\n\n<br/>now")
    assert "Hello" in s and "world" in s and "now" in s
    assert "<" not in s and ">" not in s
    assert "  " not in s  # collapsed


# --------------------------------------------------------------------------- #
# Index lookup
# --------------------------------------------------------------------------- #


def _idx(*titles: str) -> UpdatesIndex:
    items = [
        AzureUpdate(id=str(i), title=t, status="nowAvailable",
                    description=f"desc for {t}", ga_date="2026-01-01",
                    preview_date="", disclosure_date="", url="https://example/")
        for i, t in enumerate(titles)
    ]
    return UpdatesIndex.build(items)


def test_lookup_exact_normalized() -> None:
    idx = _idx("Generally available: Azure Foo")
    u = idx.lookup("generally available azure FOO!")
    assert u is not None and u.title.endswith("Azure Foo")


def test_lookup_substring() -> None:
    idx = _idx("Public preview: AKS automatic mode for node pools")
    u = idx.lookup("AKS automatic mode for node pools")
    assert u is not None and "AKS automatic" in u.title


def test_lookup_token_overlap_above_threshold() -> None:
    idx = _idx("Generally available: Azure Container Apps serverless GPUs")
    u = idx.lookup("Container Apps serverless GPUs are generally available")
    assert u is not None


def test_lookup_returns_none_below_threshold() -> None:
    idx = _idx("Generally available: Azure Foo Bar Baz")
    assert idx.lookup("totally unrelated quantum widget") is None


def test_lookup_empty_title_returns_none() -> None:
    idx = _idx("Anything")
    assert idx.lookup("") is None
    assert idx.lookup("   ") is None


# --------------------------------------------------------------------------- #
# Prompt formatting
# --------------------------------------------------------------------------- #


def test_format_for_prompt_includes_key_fields_and_truncates() -> None:
    u = AzureUpdate(
        id="x", title="Generally available: Foo",
        status="nowAvailable", description="word " * 1000,
        ga_date="2026-04-15", preview_date="", disclosure_date="",
        url="https://azure.microsoft.com/en-us/updates/?id=x",
    )
    s = format_for_prompt(u, max_chars=200)
    assert "Official title: Generally available: Foo" in s
    assert "Status: nowAvailable" in s
    assert "GA date: 2026-04-15" in s
    assert "Source: https://azure.microsoft.com" in s
    # Description must be truncated with an ellipsis
    assert "…" in s
