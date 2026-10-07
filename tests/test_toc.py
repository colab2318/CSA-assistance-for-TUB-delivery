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


def test_load_tub_updates_export_with_title_and_category(tmp_path: Path) -> None:
    p = tmp_path / "updates.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Update Type", "Service", "Category", "Title", "Published Date", "Link"])
    ws.append([
        "Public Preview",
        "Azure Bastion",
        "Networking",
        "Public Preview: IPv6 dual-stack support for Azure Bastion",
        "Aug 26, 2026",
        "https://azure.microsoft.com/en-us/updates/?id=570025",
    ])
    wb.save(str(p))

    entries = load_toc_xlsx(p)

    assert entries == [
        TocEntry(
            "Public Preview: IPv6 dual-stack support for Azure Bastion",
            "Networking",
            (),
            source="xlsx",
            source_urls=("https://azure.microsoft.com/en-us/updates/?id=570025",),
        )
    ]


def test_load_toc_collects_official_cell_hyperlinks(tmp_path: Path) -> None:
    p = tmp_path / "updates.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Title", "Official documentation"])
    ws.append(["Future Azure feature", "Microsoft Learn"])
    ws["B2"].hyperlink = (
        "https://learn.microsoft.com/en-us/azure/example-service/configure"
    )
    wb.save(str(p))

    entries = load_toc_xlsx(p)

    assert entries[0].source_urls == (
        "https://learn.microsoft.com/en-us/azure/example-service/configure",
    )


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


def test_reconcile_uses_deck_category_when_toc_category_is_missing() -> None:
    xlsx_entries = [TocEntry("Future update", None, (), source="xlsx")]
    deck_entries = [
        TocEntry("Future update", "AI + machine learning", (12,), source="deck")
    ]

    entries = reconcile(xlsx_entries, deck_entries)

    assert entries[0].section == "AI + machine learning"
    assert entries[0].slide_indices == (12,)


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


def test_reconcile_fills_missing_slide_from_normalized_title() -> None:
    xlsx = [
        TocEntry(
            "Azure Developer CLI (azd) - August 2026",
            "Developer Tools",
            (),
            source="xlsx",
        )
    ]
    deck = [TocEntry("Azure Developer CLI (azd): August 2026", None, (15,), source="deck")]

    out = reconcile(xlsx, deck)

    assert out[0].slide_indices == (15,)
    assert out[0].mismatch is False
