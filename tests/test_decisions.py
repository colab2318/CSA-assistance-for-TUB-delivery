from __future__ import annotations

from pathlib import Path

from app.decisions import (
    Decision,
    apply_overrides,
    build_decisions,
    default_keep,
    kept_slide_indices,
    load_last_decisions,
    memory_path,
    save_decisions,
)
from app.inventory import CustomerInventory
from app.toc import TocEntry
from app.topics import Relevance


def _entries() -> list[TocEntry]:
    return [
        TocEntry("AKS Automatic", "Compute", (12, 13), source="xlsx"),
        TocEntry("Cosmos DB news", "Data", (20,), source="xlsx"),
        TocEntry("Networking enhancements", "Network", (30, 31), source="xlsx"),
    ]


def _map() -> dict[str, list[str]]:
    return {
        "AKS": ["microsoft.containerservice/managedclusters"],
        "Networking": ["microsoft.network/*"],
    }


def test_default_keep_policy() -> None:
    assert default_keep(Relevance.HIGH) is True
    assert default_keep(Relevance.MEDIUM) is True
    assert default_keep(Relevance.LOW) is False


def test_build_decisions_high_kept_low_removed() -> None:
    inv = CustomerInventory(
        tenant_id_hash="sha256:t",
        resource_types={"microsoft.containerservice/managedclusters": 2},
        subscription_count=1,
    )
    decisions = build_decisions(_entries(), _map(), inv)
    by_title = {d.update_title: d for d in decisions}
    assert by_title["AKS Automatic"].keep is True
    assert by_title["AKS Automatic"].relevance == "HIGH"
    assert by_title["Cosmos DB news"].keep is False  # LOW
    assert by_title["Networking enhancements"].keep is True  # MEDIUM (no match but topic in title)


def test_prior_decisions_carry_over() -> None:
    decisions = build_decisions(_entries(), _map(), None, prior={"Cosmos DB news": True})
    by_title = {d.update_title: d for d in decisions}
    assert by_title["Cosmos DB news"].keep is True
    assert by_title["Cosmos DB news"].carried_over is True
    assert by_title["AKS Automatic"].carried_over is False


def test_kept_slide_indices() -> None:
    decisions = [
        Decision("a", True, "HIGH", (), (1, 2)),
        Decision("b", False, "LOW", (), (10,)),
        Decision("c", True, "MEDIUM", (), (20, 21)),
    ]
    assert kept_slide_indices(decisions) == {1, 2, 20, 21}


def test_apply_overrides_keep_and_remove() -> None:
    decisions = [
        Decision("a", True, "HIGH", (), (1,)),
        Decision("b", True, "HIGH", (), (2,)),
        Decision("c", True, "HIGH", (), (3,)),
        Decision("d", False, "LOW", (), (4,)),
    ]
    apply_overrides(decisions, "2-3:remove;4:keep")
    assert [d.keep for d in decisions] == [True, False, False, True]


def test_apply_overrides_invalid_indices_ignored() -> None:
    decisions = [Decision("a", True, "HIGH", (), (1,))]
    apply_overrides(decisions, "99:remove")
    assert decisions[0].keep is True


def test_memory_roundtrip(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = memory_path("11111111-1111-1111-1111-111111111111")
    assert path is not None
    save_decisions(path, [Decision("AKS", True, "HIGH", (), (1,))])
    loaded = load_last_decisions(path)
    assert loaded == {"AKS": True}


def test_memory_path_none_when_no_tenant() -> None:
    assert memory_path(None) is None
    assert memory_path("") is None
    assert load_last_decisions(None) == {}


def test_consumption_evidence_rates_update_high_and_keeps_it() -> None:
    decisions = build_decisions(
        _entries(), _map(), None, consumption_titles={"Cosmos DB news"}
    )
    by_title = {d.update_title: d for d in decisions}
    assert by_title["Cosmos DB news"].relevance == "HIGH"
    assert by_title["Cosmos DB news"].keep is True
    assert by_title["AKS Automatic"].relevance == "MEDIUM"


def test_prior_decision_still_overrides_consumption_default() -> None:
    decisions = build_decisions(
        _entries(), _map(), None, prior={"Cosmos DB news": False},
        consumption_titles={"Cosmos DB news"},
    )
    cosmos = next(d for d in decisions if d.update_title == "Cosmos DB news")
    assert cosmos.relevance == "HIGH" and cosmos.keep is False and cosmos.carried_over