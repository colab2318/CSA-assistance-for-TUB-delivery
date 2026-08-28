from __future__ import annotations

from app.logging_utils import safe_log


def test_redacts_sensitive_keys() -> None:
    out = safe_log({"client_secret": "abc", "ok": "value"})
    assert out["client_secret"].startswith("sha256:")
    assert out["ok"] == "value"


def test_redacts_inline_guids() -> None:
    out = safe_log("tenant 11111111-2222-3333-4444-555555555555 here")
    assert "11111111" not in out
    assert "sha256:" in out


def test_nested_structures() -> None:
    out = safe_log({"nested": {"token": "xyz", "list": [{"api_key": "k"}, "plain"]}})
    assert out["nested"]["token"].startswith("sha256:")
    assert out["nested"]["list"][0]["api_key"].startswith("sha256:")
    assert out["nested"]["list"][1] == "plain"
