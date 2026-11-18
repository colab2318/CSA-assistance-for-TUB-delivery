"""Keep/remove decisions, defaulting policy, per-customer memory, and review TUI."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .inventory import CustomerInventory
from .topics import Relevance, TopicMatch, score
from .toc import TocEntry

log = logging.getLogger(__name__)


@dataclass
class Decision:
    update_title: str
    keep: bool
    relevance: str
    matched_types: tuple[str, ...]
    slide_indices: tuple[int, ...]
    carried_over: bool = False
    section: str | None = None


def default_keep(relevance: Relevance) -> bool:
    """Spec FR6.2: keep HIGH/MEDIUM by default; suggest remove for LOW."""
    return relevance in (Relevance.HIGH, Relevance.MEDIUM)


def build_decisions(
    entries: list[TocEntry],
    topic_map: dict[str, list[str]],
    inventory: CustomerInventory | None,
    prior: dict[str, bool] | None = None,
    consumption_titles: set[str] | None = None,
) -> list[Decision]:
    """Score each TOC entry and produce a default Decision per Update Title.

    If `prior` (last-run decisions for this customer) contains the title, that value
    overrides the default and the decision is flagged carried_over=True.
    Titles in `consumption_titles` match a service with current Azure consumption (ACR)
    evidence, which is direct proof of use, so they are rated HIGH.
    """
    prior = prior or {}
    consumption_titles = consumption_titles or set()
    out: list[Decision] = []
    for e in entries:
        match: TopicMatch = score(e.update_title, topic_map, inventory)
        if e.update_title in consumption_titles and match.relevance != Relevance.HIGH:
            match = TopicMatch(Relevance.HIGH, match.matched_types)
        if e.update_title in prior:
            keep = bool(prior[e.update_title])
            carried = True
        else:
            keep = default_keep(match.relevance)
            carried = False
        out.append(
            Decision(
                update_title=e.update_title,
                keep=keep,
                relevance=match.relevance.value,
                matched_types=match.matched_types,
                slide_indices=e.slide_indices,
                carried_over=carried,
                section=e.section,
            )
        )
    return out


def kept_slide_indices(decisions: list[Decision]) -> set[int]:
    return {i for d in decisions if d.keep for i in d.slide_indices}


# ---------- per-customer memory ----------

def _hash_tenant(tenant_id: str) -> str:
    return hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:16]


def memory_path(
    customer_tenant_id: str | None,
    owner_key: str | None = None,
) -> Path | None:
    """Return the per-customer last_decisions.json path, or None when no tenant given.

    ``owner_key`` isolates each signed-in user's remembered decisions in hosted deployments;
    the local single-user app keeps the original location.
    """
    if not customer_tenant_id:
        return None
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant"
    if owner_key:
        base = base / "users" / owner_key
    return base / "customers" / _hash_tenant(customer_tenant_id) / "last_decisions.json"


def load_last_decisions(path: Path | None) -> dict[str, bool]:
    if path is None or not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): bool(v) for k, v in data.get("decisions", {}).items()}
    except (OSError, json.JSONDecodeError) as e:
        log.warning("failed to load prior decisions: %s", type(e).__name__)
        return {}


def clear_last_decisions(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def save_decisions(path: Path | None, decisions: list[Decision]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "decisions": {d.update_title: d.keep for d in decisions},
        "detail": [
            {**asdict(d), "matched_types": list(d.matched_types),
             "slide_indices": list(d.slide_indices)}
            for d in decisions
        ],
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


# ---------- TUI ----------

def render_review_table(decisions: list[Decision], console: Console | None = None) -> None:
    """Render the review table to the console."""
    console = console or Console()
    table = Table(title="Keep/Remove Review", show_lines=False)
    table.add_column("#", justify="right", style="dim")
    table.add_column("Update Title")
    table.add_column("Slides", justify="right")
    table.add_column("Relevance")
    table.add_column("Keep", justify="center")
    table.add_column("Matched", overflow="fold")
    table.add_column("Source", justify="center")
    for i, d in enumerate(decisions, 1):
        keep = "[green]Y[/green]" if d.keep else "[red]N[/red]"
        rel_color = {"HIGH": "green", "MEDIUM": "yellow", "LOW": "dim"}[d.relevance]
        rel = f"[{rel_color}]{d.relevance}[/{rel_color}]"
        src = "[cyan]carried[/cyan]" if d.carried_over else ""
        table.add_row(
            str(i),
            d.update_title,
            str(len(d.slide_indices)),
            rel,
            keep,
            ", ".join(d.matched_types) or "-",
            src,
        )
    console.print(table)


def apply_overrides(decisions: list[Decision], spec: str) -> list[Decision]:
    """Apply a CLI override spec like '3,7-9:remove;1:keep' to the decisions list.

    Indices are 1-based as shown in the table. Unknown indices are ignored.
    """
    if not spec.strip():
        return decisions
    n = len(decisions)
    for clause in spec.split(";"):
        if ":" not in clause:
            continue
        ranges, action = clause.split(":", 1)
        action = action.strip().lower()
        if action not in ("keep", "remove"):
            continue
        target = action == "keep"
        for part in ranges.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-", 1)
                if a.isdigit() and b.isdigit():
                    for idx in range(int(a), int(b) + 1):
                        if 1 <= idx <= n:
                            decisions[idx - 1].keep = target
            elif part.isdigit():
                idx = int(part)
                if 1 <= idx <= n:
                    decisions[idx - 1].keep = target
    return decisions
