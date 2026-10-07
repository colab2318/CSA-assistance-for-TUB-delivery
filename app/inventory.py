"""Customer Azure inventory via Azure Resource Graph (read-only).

Uses the ARM REST endpoint directly (no extra SDK dep). Scope is restricted to:
  - subscription enumeration
  - a single read-only KQL query against Microsoft.ResourceGraph
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
from dataclasses import dataclass, field
from typing import Callable

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from .errors import InventoryError
from .logging_utils import redact_text

log = logging.getLogger(__name__)

ARM_BASE = "https://management.azure.com"
RG_QUERY_URL = f"{ARM_BASE}/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01"
SUBSCRIPTIONS_URL = f"{ARM_BASE}/subscriptions?api-version=2022-12-01"

TokenProvider = Callable[[], str]

INVENTORY_QUERY = (
    "Resources "
    "| extend t = tolower(type), loc = tolower(location) "
    "| summarize n = count() by t, loc "
    "| project type = t, location = loc, count = n"
)


@dataclass(frozen=True)
class CustomerInventory:
    tenant_id_hash: str
    resource_types: dict[str, int] = field(default_factory=dict)
    regions: dict[str, int] = field(default_factory=dict)
    subscription_count: int = 0


_FRIENDLY_TYPE_ALIASES = {
    "application gateway": "microsoft.network/applicationgateways",
    "app service": "microsoft.web/sites",
    "app services": "microsoft.web/sites",
    "azure cosmos db": "microsoft.documentdb/databaseaccounts",
    "azure kubernetes service": "microsoft.containerservice/managedclusters",
    "azure machine learning workspace": "microsoft.machinelearningservices/workspaces",
    "azure sql database hyperscale": "microsoft.sql/servers/databases",
    "container app": "microsoft.app/containerapps",
    "container apps": "microsoft.app/containerapps",
    "container registry": "microsoft.containerregistry/registries",
    "cosmos db account": "microsoft.documentdb/databaseaccounts",
    "event grid system topic": "microsoft.eventgrid/systemtopics",
    "event grid topic": "microsoft.eventgrid/topics",
    "event hubs namespace": "microsoft.eventhub/namespaces",
    "key vault": "microsoft.keyvault/vaults",
    "kubernetes service": "microsoft.containerservice/managedclusters",
    "load balancer": "microsoft.network/loadbalancers",
    "log analytics workspace": "microsoft.operationalinsights/workspaces",
    "managed identity": "microsoft.managedidentity/userassignedidentities",
    "network interface": "microsoft.network/networkinterfaces",
    "network security group": "microsoft.network/networksecuritygroups",
    "private endpoint": "microsoft.network/privateendpoints",
    "public ip address": "microsoft.network/publicipaddresses",
    "recovery services vault": "microsoft.recoveryservices/vaults",
    "route table": "microsoft.network/routetables",
    "service bus namespace": "microsoft.servicebus/namespaces",
    "snapshot": "microsoft.compute/snapshots",
    "sql database": "microsoft.sql/servers/databases",
    "sql server": "microsoft.sql/servers",
    "storage account": "microsoft.storage/storageaccounts",
    "synapse workspace": "microsoft.synapse/workspaces",
    "virtual machine": "microsoft.compute/virtualmachines",
    "virtual machine scale set": "microsoft.compute/virtualmachinescalesets",
    "virtual machines": "microsoft.compute/virtualmachines",
    "virtual network": "microsoft.network/virtualnetworks",
}


def _header_key(value: str) -> str:
    return "".join(c for c in value.casefold() if c.isalnum())


def inventory_from_csv(content: bytes) -> CustomerInventory:
    """Parse raw or summarized Azure Resource Graph/Portal CSV inventory."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise InventoryError("inventory CSV must use UTF-8 encoding") from e

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise InventoryError("inventory CSV is empty or has no header row")
    headers = {_header_key(name): name for name in reader.fieldnames if name}
    type_header = next(
        (headers[key] for key in ("type", "resourcetype") if key in headers),
        None,
    )
    if type_header is None:
        raise InventoryError("inventory CSV must include a Type or Resource Type column")
    location_header = next(
        (headers[key] for key in ("location", "region") if key in headers),
        None,
    )
    subscription_header = next(
        (headers[key] for key in ("subscriptionid", "subscription") if key in headers),
        None,
    )
    count_header = next(
        (headers[key] for key in ("count", "resourcecount") if key in headers),
        None,
    )

    resource_types: dict[str, int] = {}
    regions: dict[str, int] = {}
    subscriptions: set[str] = set()
    row_count = 0
    for row_number, row in enumerate(reader, start=2):
        raw_type = str(row.get(type_header) or "").strip()
        if not raw_type:
            continue
        row_count += 1
        resource_type = _FRIENDLY_TYPE_ALIASES.get(raw_type.casefold(), raw_type.casefold())
        count = 1
        if count_header and str(row.get(count_header) or "").strip():
            try:
                count = int(str(row[count_header]).replace(",", "").strip())
            except ValueError as e:
                raise InventoryError(f"inventory CSV row {row_number} has an invalid count") from e
            if count < 0:
                raise InventoryError(f"inventory CSV row {row_number} has a negative count")
        resource_types[resource_type] = resource_types.get(resource_type, 0) + count

        if location_header:
            location = str(row.get(location_header) or "").strip().casefold()
            if location:
                regions[location] = regions.get(location, 0) + count
        if subscription_header:
            subscription = str(row.get(subscription_header) or "").strip()
            if subscription:
                subscriptions.add(subscription)

    if row_count == 0:
        raise InventoryError("inventory CSV contains no resource rows")
    return CustomerInventory(
        tenant_id_hash="offline-csv",
        resource_types=resource_types,
        regions=regions,
        subscription_count=len(subscriptions),
    )


def _hash_id(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


class _TransientHTTPError(Exception):
    pass


_TRANSIENT_STATUS = {408, 429, 500, 502, 503, 504}


@retry(
    retry=retry_if_exception_type((_TransientHTTPError, httpx.TransportError, httpx.TimeoutException)),
    stop=stop_after_attempt(3),
    wait=wait_exponential_jitter(initial=1, max=10),
    reraise=True,
)
def _arm_request(method: str, url: str, token: str, *, json: dict | None = None) -> httpx.Response:
    with httpx.Client(timeout=60.0) as client:
        resp = client.request(
            method,
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json=json,
        )
        if resp.status_code in _TRANSIENT_STATUS:
            log.info("ARM %s -> %d (transient)", _redact_url(url), resp.status_code)
            raise _TransientHTTPError(str(resp.status_code))
        if resp.status_code >= 400:
            # Surface the ARM error code/message so the UI banner is actionable, with customer
            # identifiers (subscription/object IDs, UPNs) hashed. Never log the raw body.
            detail = redact_text(_extract_arm_error_detail(resp))
            log.warning("ARM %s -> %d%s", _redact_url(url), resp.status_code, detail)
            raise InventoryError(f"ARM call failed ({resp.status_code}):{detail}")
        return resp


def _extract_arm_error_detail(resp: httpx.Response) -> str:
    """Walk an Azure error envelope and return a single-line human-readable message.

    Azure errors look like:
      { "error": { "code": "X", "message": "Y",
                   "details": [ { "code": "...", "message": "..." }, ... ] } }
    Resource Graph in particular often hides the real reason inside details[].
    """
    try:
        body = resp.json()
    except Exception:
        return " " + (resp.text[:300] if resp.text else "")
    if not isinstance(body, dict):
        return " " + (resp.text[:300] if resp.text else "")
    err = body.get("error")
    if not isinstance(err, dict):
        return " " + (resp.text[:300] if resp.text else "")
    parts = [f"{err.get('code', '')}: {err.get('message', '')}".strip()]
    details = err.get("details") or []
    if isinstance(details, list):
        for d in details:
            if not isinstance(d, dict):
                continue
            sub = f"[{d.get('code', '')}] {d.get('message', '')}".strip()
            if sub.strip("[]: "):
                parts.append(sub)
    return " " + " | ".join(p for p in parts if p)


def _redact_url(url: str) -> str:
    return redact_text(url.split("?", 1)[0])


def list_subscriptions(
    token_provider: TokenProvider,
    *,
    tenant_id: str | None = None,
) -> list[str]:
    """Return Enabled subscription IDs visible to the token, optionally filtered to a tenant.

    Resource Graph requires that every subscription in the request body belongs to the
    same tenant the bearer token was issued for; mixing tenants causes a 400. We also
    drop disabled / past-due subscriptions because they cause RG to return a generic
    BadRequest with no useful detail.
    IDs are returned as-is for use in the Resource Graph query body; do NOT log them —
    hash before logging.
    """
    try:
        resp = _arm_request("GET", SUBSCRIPTIONS_URL, token_provider())
        items = resp.json().get("value", [])
        seen: set[str] = set()
        result: list[str] = []
        wanted = tenant_id.lower() if tenant_id else None
        skipped_state = 0
        skipped_tenant = 0
        for s in items:
            sub_id = s.get("subscriptionId")
            if not sub_id:
                continue
            sub_id = str(sub_id)
            if sub_id in seen:
                continue
            if wanted and str(s.get("tenantId", "")).lower() != wanted:
                skipped_tenant += 1
                continue
            if str(s.get("state", "Enabled")).lower() != "enabled":
                skipped_state += 1
                continue
            seen.add(sub_id)
            result.append(sub_id)
        log.info(
            "subscriptions: total=%d kept=%d skipped_tenant=%d skipped_state=%d",
            len(items),
            len(result),
            skipped_tenant,
            skipped_state,
        )
        return result
    except InventoryError:
        raise
    except Exception as e:
        raise InventoryError("failed to enumerate subscriptions") from e


def fetch_inventory(
    token_provider: TokenProvider,
    *,
    customer_tenant_id: str,
    subscriptions: list[str] | None = None,
) -> CustomerInventory:
    """Run a read-only Resource Graph query and return aggregated inventory.

    Raises InventoryError on auth or query failure.
    """
    subs = (
        subscriptions
        if subscriptions is not None
        else list_subscriptions(token_provider, tenant_id=customer_tenant_id)
    )
    log.info(
        "inventory: tenant=%s subscriptions=%d",
        _hash_id(customer_tenant_id),
        len(subs),
    )

    if not subs:
        return CustomerInventory(tenant_id_hash=_hash_id(customer_tenant_id), subscription_count=0)

    body = {"subscriptions": subs, "query": INVENTORY_QUERY}
    try:
        resp = _arm_request("POST", RG_QUERY_URL, token_provider(), json=body)
        payload = resp.json()
    except InventoryError:
        raise
    except Exception as e:
        raise InventoryError("Resource Graph query failed") from e

    rows = payload.get("data", [])
    types: dict[str, int] = {}
    regions: dict[str, int] = {}
    for r in rows:
        t = str(r.get("type", "")).lower()
        loc = str(r.get("location", "")).lower()
        n = int(r.get("count", 0) or 0)
        if t:
            types[t] = types.get(t, 0) + n
        if loc:
            regions[loc] = regions.get(loc, 0) + n

    log.info("inventory: types=%d regions=%d", len(types), len(regions))
    return CustomerInventory(
        tenant_id_hash=_hash_id(customer_tenant_id),
        resource_types=types,
        regions=regions,
        subscription_count=len(subs),
    )
