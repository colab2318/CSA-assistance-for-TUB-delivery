"""Isolated, in-memory import of aggregate Resource Graph inventory."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from pydantic import BaseModel

from app.errors import InventoryError
from app.resource_graph_inventory import resource_graph_inventory_from_csv

router = APIRouter()
MAX_CSV_BYTES = 10 * 1024 * 1024


class ResourceGraphInventorySummary(BaseModel):
    resource_count: int
    resource_type_count: int
    resource_types: dict[str, int]


@router.post(
    "/api/inventory/resource-graph/upload", response_model=ResourceGraphInventorySummary
)
async def upload_resource_graph_inventory(file: UploadFile) -> ResourceGraphInventorySummary:
    if Path(file.filename or "").suffix.casefold() != ".csv":
        raise HTTPException(
            status_code=400, detail="Resource Graph inventory must be a .csv file."
        )
    content = await file.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        raise HTTPException(
            status_code=413, detail="Resource Graph inventory CSV exceeds the 10 MB limit."
        )
    try:
        counts = resource_graph_inventory_from_csv(content)
    except InventoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResourceGraphInventorySummary(
        resource_count=sum(counts.values()),
        resource_type_count=len(counts),
        resource_types=counts,
    )
