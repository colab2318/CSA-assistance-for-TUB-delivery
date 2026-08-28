"""TOC parsing & reconciliation. .xlsx is authoritative; in-deck TOC is cross-check.

If .xlsx is missing or unreadable, fall back to in-deck TOC (degraded run).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook

from .errors import TOCError


@dataclass(frozen=True)
class TocEntry:
    update_title: str
    section: str | None
    slide_indices: tuple[int, ...]
    source: str  # "xlsx" | "deck"
    mismatch: bool = False


def load_toc_xlsx(xlsx_path: Path) -> list[TocEntry]:
    """Parse the TUB-TOC spreadsheet. Expected columns include an 'Update Title' and slide info."""
    try:
        wb = load_workbook(str(xlsx_path), read_only=True, data_only=True)
    except Exception as e:
        raise TOCError(f"failed to open TOC xlsx: {xlsx_path.name}") from e

    ws = wb.active
    if ws is None:
        raise TOCError("TOC xlsx has no active sheet")

    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []

    header = [str(c).strip().lower() if c is not None else "" for c in rows[0]]
    title_col = next(
        (i for i, h in enumerate(header) if "update" in h and "title" in h),
        next((i for i, h in enumerate(header) if h == "title"), None),
    )
    if title_col is None:
        raise TOCError("TOC xlsx missing 'Update Title' or 'Title' column")
    section_col = next((i for i, h in enumerate(header) if "section" in h or "category" in h), None)
    slide_col = next((i for i, h in enumerate(header) if "slide" in h), None)

    entries: list[TocEntry] = []
    for row in rows[1:]:
        if not row or row[title_col] in (None, ""):
            continue
        title = str(row[title_col]).strip()
        section = (
            str(row[section_col]).strip()
            if section_col is not None and row[section_col]
            else None
        )
        slide_indices: tuple[int, ...] = ()
        if slide_col is not None and row[slide_col] not in (None, ""):
            slide_indices = _parse_slide_range(str(row[slide_col]))
        entries.append(TocEntry(title, section, slide_indices, source="xlsx"))
    return entries


def _parse_slide_range(spec: str) -> tuple[int, ...]:
    """Parse '12', '12-15', or '12,14-16' into a tuple of slide indices."""
    out: list[int] = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit():
                out.extend(range(int(a), int(b) + 1))
        elif part.isdigit():
            out.append(int(part))
    return tuple(out)


def reconcile(xlsx_entries: list[TocEntry], deck_entries: list[TocEntry]) -> list[TocEntry]:
    """Reconcile spreadsheet entries with deck titles while preserving explicit slide ranges."""
    def normalize_title(title: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()

    deck_by_title = {
        normalized: e
        for e in deck_entries
        if (normalized := normalize_title(e.update_title))
    }
    out: list[TocEntry] = []
    for e in xlsx_entries:
        deck = deck_by_title.get(normalize_title(e.update_title))
        mismatch = bool(
            deck and e.slide_indices and deck.slide_indices
            and deck.slide_indices != e.slide_indices
        )
        slide_indices = e.slide_indices or (deck.slide_indices if deck else ())
        out.append(
            TocEntry(e.update_title, e.section, slide_indices, source="xlsx", mismatch=mismatch)
        )
    return out


def select_slides(entries: list[TocEntry], titles: list[str] | None) -> set[int]:
    """Return the set of slide indices covered by the selected Update Titles.

    If `titles` is None or empty, returns the union of all entries' slide indices
    (i.e., the full TOC scope).
    """
    if not titles:
        return {i for e in entries for i in e.slide_indices}
    wanted = {t.strip().lower() for t in titles if t.strip()}
    return {
        i
        for e in entries
        if e.update_title.lower() in wanted
        for i in e.slide_indices
    }
