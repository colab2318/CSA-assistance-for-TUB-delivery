from __future__ import annotations

import httpx
import pytest
import respx

from app.errors import InventoryError
from app.inventory import (
    RG_QUERY_URL,
    SUBSCRIPTIONS_URL,
    fetch_inventory,
    inventory_from_csv,
    list_subscriptions,
)


@respx.mock
def test_list_subscriptions_returns_ids() -> None:
    respx.get(SUBSCRIPTIONS_URL).respond(
        200, json={"value": [{"subscriptionId": "11111111-1111-1111-1111-111111111111"},
                              {"subscriptionId": "22222222-2222-2222-2222-222222222222"}]},
    )
    out = list_subscriptions(lambda: "fake")
    assert len(out) == 2


@respx.mock
def test_fetch_inventory_aggregates_rows() -> None:
    respx.get(SUBSCRIPTIONS_URL).respond(
        200,
        json={"value": [{"subscriptionId": "abc", "tenantId": "tenant-guid", "state": "Enabled"}]},
    )
    respx.post(RG_QUERY_URL).respond(
        200,
        json={"data": [
            {"type": "Microsoft.ContainerService/managedClusters", "location": "EastUS", "count": 3},
            {"type": "microsoft.storage/storageaccounts", "location": "westus2", "count": 5},
            {"type": "microsoft.storage/storageaccounts", "location": "eastus", "count": 2},
        ]},
    )
    inv = fetch_inventory(lambda: "fake", customer_tenant_id="tenant-guid")
    assert inv.subscription_count == 1
    assert inv.resource_types["microsoft.containerservice/managedclusters"] == 3
    assert inv.resource_types["microsoft.storage/storageaccounts"] == 7
    assert inv.regions["eastus"] == 5
    assert inv.tenant_id_hash.startswith("sha256:")


@respx.mock
def test_fetch_inventory_no_subscriptions_returns_empty() -> None:
    respx.get(SUBSCRIPTIONS_URL).respond(200, json={"value": []})
    inv = fetch_inventory(lambda: "fake", customer_tenant_id="t")
    assert inv.subscription_count == 0
    assert inv.resource_types == {}


@respx.mock
def test_arm_403_raises_inventory_error() -> None:
    respx.get(SUBSCRIPTIONS_URL).respond(403, json={"error": "denied"})
    with pytest.raises(InventoryError):
        list_subscriptions(lambda: "fake")


@respx.mock
def test_arm_transient_then_success() -> None:
    respx.get(SUBSCRIPTIONS_URL).side_effect = [
        httpx.Response(503, json={"error": "transient"}),
        httpx.Response(200, json={"value": [{"subscriptionId": "x"}]}),
    ]
    out = list_subscriptions(lambda: "fake")
    assert out == ["x"]


@respx.mock
def test_token_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    secret = "arm-bearer-token-do-not-log"  # noqa: S105
    respx.get(SUBSCRIPTIONS_URL).respond(200, json={"value": []})
    list_subscriptions(lambda: secret)
    assert all(secret not in rec.getMessage() for rec in caplog.records)


def test_inventory_from_portal_csv_aggregates_friendly_types() -> None:
    content = (
        "NAME,TYPE,RESOURCE GROUP,LOCATION,SUBSCRIPTION\n"
        "aks-one,Azure Kubernetes Service,rg-one,eastus,Customer Production\n"
        "aks-two,Azure Kubernetes Service,rg-two,eastus,Customer Production\n"
        "storage-one,Storage account,rg-one,westus2,Customer Development\n"
    ).encode()

    inventory = inventory_from_csv(content)

    assert inventory.tenant_id_hash == "offline-csv"
    assert inventory.subscription_count == 2
    assert inventory.resource_types == {
        "microsoft.containerservice/managedclusters": 2,
        "microsoft.storage/storageaccounts": 1,
    }
    assert inventory.regions == {"eastus": 2, "westus2": 1}


def test_inventory_from_summary_csv_uses_count_column() -> None:
    content = (
        "Resource Type,Region,Resource Count\n"
        "microsoft.keyvault/vaults,centralus,12\n"
    ).encode()

    inventory = inventory_from_csv(content)

    assert inventory.resource_types == {"microsoft.keyvault/vaults": 12}
    assert inventory.regions == {"centralus": 12}


def test_inventory_from_csv_requires_type_column() -> None:
    with pytest.raises(InventoryError, match="Type"):
        inventory_from_csv(b"Name,Location\nthing,eastus\n")
