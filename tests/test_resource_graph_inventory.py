from __future__ import annotations

import pytest

from app.errors import InventoryError
from app.resource_graph_inventory import resource_graph_inventory_from_csv


def test_resource_graph_inventory_uses_quantities_not_row_counts() -> None:
    content = (
        b"ResourceType,Quantity\n"
        b"microsoft.compute/virtualmachines,125\n"
        b"microsoft.storage/storageaccounts,47\n"
        b"microsoft.network/virtualnetworks,22\n"
        b"microsoft.keyvault/vaults,15\n"
        b"microsoft.containerservice/managedclusters,8\n"
    )

    counts = resource_graph_inventory_from_csv(content)

    assert sum(counts.values()) == 217
    assert len(counts) == 5
    assert next(iter(counts.items())) == ("microsoft.compute/virtualmachines", 125)
    assert counts["microsoft.storage/storageaccounts"] == 47


def test_resource_graph_inventory_handles_bom_blanks_and_duplicate_types() -> None:
    content = (
        "\ufeff\n"
        " Quantity , ResourceType \r\n"
        "3,Microsoft.Storage/storageAccounts\r\n"
        ",\r\n"
        "   \r\n"
        "4,microsoft.storage/storageaccounts\r\n"
        "2,00123\r\n"
    ).encode("utf-8")

    assert resource_graph_inventory_from_csv(content) == {
        "microsoft.storage/storageaccounts": 7,
        "00123": 2,
    }


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"ResourceType\nmicrosoft.compute/virtualmachines\n",
        b"Quantity\n125\n",
        b"ResourceType,ResourceType\none,two\n",
        b"ResourceType,Quantity,Name\nmicrosoft.compute/virtualmachines,125,unnecessary\n",
    ],
)
def test_resource_graph_inventory_requires_only_the_two_columns(content: bytes) -> None:
    with pytest.raises(InventoryError, match="ResourceType and Quantity"):
        resource_graph_inventory_from_csv(content)


@pytest.mark.parametrize("quantity", ["0", "-1", "1.5", "1e3", "true", "", "1_000"])
def test_resource_graph_inventory_rejects_non_positive_integers(quantity: str) -> None:
    content = f"ResourceType,Quantity\nmicrosoft.compute/virtualmachines,{quantity}\n".encode()

    with pytest.raises(InventoryError, match=r"row 2.*Quantity.*positive integer"):
        resource_graph_inventory_from_csv(content)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"ResourceType,Quantity\n,125\n", r"row 2.*ResourceType"),
        (b"ResourceType,Quantity\n\n,\n", "no resource rows"),
        (b"ResourceType,Quantity\nmicrosoft.compute/virtualmachines,2,extra\n", r"row 2"),
        (b'ResourceType,Quantity\n"unterminated,2\n', "valid CSV"),
        (b"ResourceType,Quantity\n\xff,2\n", "UTF-8"),
    ],
)
def test_resource_graph_inventory_reports_invalid_csv(content: bytes, message: str) -> None:
    with pytest.raises(InventoryError, match=message):
        resource_graph_inventory_from_csv(content)
