from __future__ import annotations

from pathlib import Path

from app.inventory import CustomerInventory
from app.topics import Relevance, load_topic_map, score


def _inv(types: dict[str, int]) -> CustomerInventory:
    return CustomerInventory(tenant_id_hash="sha256:test", resource_types=types, subscription_count=1)


def _map() -> dict[str, list[str]]:
    return {
        "AKS": ["microsoft.containerservice/managedclusters"],
        "Networking": ["microsoft.network/*"],
        "Azure OpenAI": ["microsoft.cognitiveservices/accounts"],
    }


def test_high_when_resource_type_matches() -> None:
    inv = _inv({"microsoft.containerservice/managedclusters": 2})
    m = score("AKS Automatic", _map(), inv)
    assert m.relevance == Relevance.HIGH
    assert "microsoft.containerservice/managedclusters" in m.matched_types


def test_wildcard_match() -> None:
    inv = _inv({"microsoft.network/virtualnetworks": 4})
    m = score("Networking enhancements", _map(), inv)
    assert m.relevance == Relevance.HIGH


def test_medium_when_topic_in_title_but_no_match() -> None:
    inv = _inv({"microsoft.storage/storageaccounts": 1})
    m = score("AKS Updates", _map(), inv)
    assert m.relevance == Relevance.MEDIUM


def test_low_when_no_topic_keyword() -> None:
    inv = _inv({"microsoft.storage/storageaccounts": 1})
    m = score("Cosmos DB news", _map(), inv)
    assert m.relevance == Relevance.LOW


def test_no_inventory_defaults_medium() -> None:
    m = score("Anything", _map(), None)
    assert m.relevance == Relevance.MEDIUM


def test_load_topic_map_merges_with_override(tmp_path: Path) -> None:
    base = tmp_path / "base.yaml"
    override = tmp_path / "user.yaml"
    base.write_text("AKS:\n  - microsoft.containerservice/managedclusters\n", encoding="utf-8")
    override.write_text("AKS:\n  - microsoft.kubernetes/connectedclusters\n", encoding="utf-8")
    merged = load_topic_map(base, override)
    assert merged["AKS"] == ["microsoft.kubernetes/connectedclusters"]


def test_load_topic_map_skips_missing_paths(tmp_path: Path) -> None:
    base = tmp_path / "base.yaml"
    base.write_text("AKS: [a, b]\n", encoding="utf-8")
    merged = load_topic_map(base, tmp_path / "missing.yaml")
    assert merged["AKS"] == ["a", "b"]
