from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook

from app.errors import TOCError
from app.toc import TocEntry, load_toc_xlsx, reconcile, select_slides


def _make_xlsx(path: Path, rows: list[tuple[str, str | None, str | None]]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(["Update Title", "Section", "Slide"])
    for r in rows:
        ws.append(list(r))
    wb.save(str(path))


def test_load_toc_basic(tmp_path: Path) -> None:
    p = tmp_path / "toc.xlsx"
    _make_xlsx(p, [
        ("AKS Automatic", "Compute", "12-14"),
        ("Azure OpenAI updates", "AI", "20"),
        ("Networking enhancements", "Network", "30,32-33"),
    ])
    entries = load_toc_xlsx(p)
    assert len(entries) == 3
    assert entries[0].slide_indices == (12, 13, 14)
    assert entries[1].slide_indices == (20,)
    assert entries[2].slide_indices == (30, 32, 33)


def test_load_toc_missing_title_column_raises(tmp_path: Path) -> None:
    p = tmp_path / "bad.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Foo", "Bar"])
    ws.append(["x", "y"])
    wb.save(str(p))
    with pytest.raises(TOCError):
        load_toc_xlsx(p)


def test_select_slides_all_when_no_titles() -> None:
    entries = [
        TocEntry("A", None, (1, 2), source="xlsx"),
        TocEntry("B", None, (5,), source="xlsx"),
    ]
    assert select_slides(entries, None) == {1, 2, 5}
    assert select_slides(entries, []) == {1, 2, 5}


def test_select_slides_filters_case_insensitive() -> None:
    entries = [
        TocEntry("AKS Automatic", None, (12, 13), source="xlsx"),
        TocEntry("Azure OpenAI", None, (20,), source="xlsx"),
    ]
    assert select_slides(entries, ["aks automatic"]) == {12, 13}


def test_reconcile_flags_mismatch() -> None:
    xlsx = [TocEntry("AKS", None, (10, 11), source="xlsx")]
    deck = [TocEntry("AKS", None, (10, 12), source="deck")]
    out = reconcile(xlsx, deck)
    assert out[0].mismatch is True


def test_reconcile_no_mismatch_when_deck_silent() -> None:
    xlsx = [TocEntry("AKS", None, (10, 11), source="xlsx")]
    deck: list[TocEntry] = []
    out = reconcile(xlsx, deck)
    assert out[0].mismatch is False
