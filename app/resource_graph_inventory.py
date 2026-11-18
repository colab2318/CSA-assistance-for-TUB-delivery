"""Validation for the two-column Resource Graph inventory export."""

from __future__ import annotations

import csv
import io
import re

from .errors import InventoryError


def resource_graph_inventory_from_csv(content: bytes) -> dict[str, int]:
    """Return resource counts without collecting resource-level information."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InventoryError("Resource Graph inventory CSV must use UTF-8 encoding.") from exc

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    column_error = (
        "Resource Graph inventory CSV must contain only the ResourceType and Quantity columns. "
        "Download the results of the provided Resource Graph query."
    )
    counts: dict[str, int] = {}
    try:
        header = next((row for row in reader if any(value.strip() for value in row)), None)
        if header is None:
            raise InventoryError(column_error)
        columns = [value.strip().casefold() for value in header]
        if len(columns) != 2 or set(columns) != {"resourcetype", "quantity"}:
            raise InventoryError(column_error)
        type_column = columns.index("resourcetype")
        quantity_column = columns.index("quantity")

        for row in reader:
            if not any(value.strip() for value in row):
                continue
            row_number = reader.line_num
            if len(row) != 2:
                raise InventoryError(
                    f"Resource Graph inventory CSV row {row_number} must have exactly two values: "
                    "ResourceType and Quantity."
                )
            resource_type = row[type_column].strip().casefold()
            if not resource_type:
                raise InventoryError(
                    f"Resource Graph inventory CSV row {row_number}: "
                    "ResourceType must be a non-empty string."
                )
            raw_quantity = row[quantity_column].strip()
            quantity_error = (
                f"Resource Graph inventory CSV row {row_number}: "
                "Quantity must be a positive integer, such as 125."
            )
            if re.fullmatch(r"[0-9]+", raw_quantity) is None:
                raise InventoryError(quantity_error)
            try:
                quantity = int(raw_quantity)
            except ValueError as exc:
                raise InventoryError(quantity_error) from exc
            if quantity <= 0:
                raise InventoryError(quantity_error)
            counts[resource_type] = counts.get(resource_type, 0) + quantity
    except csv.Error as exc:
        raise InventoryError(
            "The file is not valid CSV. Download the query results as CSV and try again."
        ) from exc

    if not counts:
        raise InventoryError("Resource Graph inventory CSV contains no resource rows.")
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
