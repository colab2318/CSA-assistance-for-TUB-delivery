from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from pptx import Presentation

from app import demo_examples
from app.demo_examples import (
    DemoExample,
    extract_deck_examples,
    format_demo_example,
    format_demo_examples,
    load_demo_examples,
    read_transcript,
    select_demo_examples,
)
from app.pptx_io import DEMO_SCRIPT_BEGIN


def _rename_layout(layout: object, name: str) -> None:
    layout._element.cSld.set("name", name)  # type: ignore[attr-defined]


def _add_slide(prs: Presentation, layout_index: int, title: str, body: str, notes: str) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[layout_index])
    slide.shapes.title.text = title
    if body:
        slide.placeholders[1].text_frame.text = body
    if notes:
        slide.notes_slide.notes_text_frame.text = notes


def _demo_deck(path: Path) -> Path:
    prs = Presentation()
    _rename_layout(prs.slide_layouts[0], "Demo Topic Slide")
    _rename_layout(prs.slide_layouts[1], "Demo Content")
    _add_slide(
        prs,
        3,
        "Regular update",
        "Not a demo layout, so this long body text must never become a learned demo example.",
        "Speaker notes for a regular update slide that is not a demo.",
    )
    _add_slide(
        prs,
        0,
        "Generally Available: Example Capability",
        "",
        "Search for Example from the portal\nSelect Create\nSet Mode to Enabled\nClick Save",
    )
    _add_slide(
        prs,
        1,
        "Generally Available: Example Capability",
        "What's needed for the demo\nSubscription\nPre-create\nAn example resource\n"
        "Demo\nShow how to enable the capability and observe the result",
        "Hints\nRemember to clear browser history\nVerify portal login before presentations",
    )
    _add_slide(
        prs,
        1,
        "CSA Demo Environment Setup \u2013 Presenter Only",
        "Generated setup slide that must never be learned from by the example loader.",
        "",
    )
    _add_slide(
        prs,
        0,
        "Generated demo",
        "",
        f"{DEMO_SCRIPT_BEGIN}\nGenerated presenter script that must be ignored entirely.",
    )
    prs.save(str(path))
    return path


def test_deck_examples_use_demo_layouts_and_merge_topic_with_content(tmp_path: Path) -> None:
    examples = extract_deck_examples(_demo_deck(tmp_path / "2026_01 TUB.pptx"))

    assert len(examples) == 1
    example = examples[0]
    assert example.kind == "deck"
    assert example.title == "Generally Available: Example Capability"
    assert example.source == "2026_01 TUB.pptx, slides 2-3"
    assert "Pre-create" in example.content
    assert "Set Mode to Enabled" in example.presenter_notes
    assert "Remember to clear browser history" in example.presenter_notes


def test_vtt_transcript_drops_timings_and_keeps_speakers(tmp_path: Path) -> None:
    path = tmp_path / "Example demo.vtt"
    path.write_text(
        "WEBVTT\n\n1\n00:00:01.000 --> 00:00:04.000\n<v Presenter>Open the portal and search."
        "</v>\n\n2\n00:00:04.000 --> 00:00:08.000\n<v Presenter>Select Create.</v>\n",
        encoding="utf-8",
    )

    text = read_transcript(path)

    assert "-->" not in text
    assert "WEBVTT" not in text
    assert text.splitlines() == ["Presenter: Open the portal and search.", "Select Create."]


def test_docx_transcript_is_read_without_extra_dependencies(tmp_path: Path) -> None:
    path = tmp_path / "Demo transcript.docx"
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{ns}"><w:body>'
            "<w:p><w:r><w:t>Open the portal.</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Select </w:t></w:r><w:r><w:t>Create.</w:t></w:r></w:p>"
            "</w:body></w:document>",
        )

    assert read_transcript(path) == "Open the portal.\nSelect Create."


def test_load_uses_cache_and_prefers_newest_duplicate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decks = tmp_path / "decks"
    transcripts = tmp_path / "transcripts"
    decks.mkdir()
    transcripts.mkdir()
    older = _demo_deck(decks / "older.pptx")
    newer = _demo_deck(decks / "newer.pptx")
    import os

    os.utime(older, (1_000_000, 1_000_000))
    (transcripts / "README.md").write_text("Ignored helper text " * 10, encoding="utf-8")
    (transcripts / "walkthrough.txt").write_text(
        "Open the portal, search for the service, select Create, enter a name, and run the "
        "sample request to show the result.",
        encoding="utf-8",
    )
    cache = tmp_path / "cache.json"

    first = load_demo_examples([transcripts, decks], cache_path=cache)

    assert sorted(e.kind for e in first) == ["deck", "transcript"]
    assert next(e for e in first if e.kind == "deck").source.startswith(newer.name)
    assert cache.exists()

    def fail(_: Path) -> list[DemoExample]:
        raise AssertionError("cached files must not be parsed again")

    monkeypatch.setattr(demo_examples, "extract_deck_examples", fail)
    second = load_demo_examples([transcripts, decks], cache_path=cache)
    assert second == first


def test_unreadable_example_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "broken.pptx").write_bytes(b"not a deck")
    (tmp_path / "broken.docx").write_bytes(b"not a document")

    assert load_demo_examples([tmp_path]) == []


def _example(title: str, kind: str, text: str) -> DemoExample:
    return DemoExample(source=f"{title}.src", title=title, content=text,
                       presenter_notes="", kind=kind)


def test_selection_ranks_by_similarity_and_keeps_both_kinds() -> None:
    examples = [
        _example("Widget replication", "deck", "Enable widget replication. Select Save."),
        _example("Gadget pricing", "deck", "Compare gadget pricing tiers."),
        _example("Unrelated recording", "transcript", "Click Create and run the sample."),
        _example("Other demo", "deck", "Something different."),
    ]

    selected = select_demo_examples(
        examples,
        update_title="Generally Available: Widget replication for Example Storage",
        limit=2,
    )

    assert [e.title for e in selected] == ["Widget replication", "Unrelated recording"]


def test_formatting_respects_budgets_and_prefers_procedural_transcript_windows() -> None:
    chatter = "Welcome everyone to the session about many things.\n" * 60
    actions = "Select Create, enter the name, click Review and create, then run the sample.\n" * 6
    transcript = _example("Recording", "transcript", chatter + actions + chatter)
    deck = DemoExample(
        source="deck.pptx, slides 1-2",
        title="Deck demo",
        content="Pre-create\n" + "resource " * 600,
        presenter_notes="Select the feature and click Register.",
        kind="deck",
    )

    formatted_transcript = format_demo_example(transcript, max_chars=1200)
    formatted = format_demo_examples([deck, transcript], max_total_chars=3000)

    assert len(formatted_transcript) <= 1200
    assert "click Review and create" in formatted_transcript
    assert "PRESENTER NOTES:\nSelect the feature" in formatted[0]
    assert sum(len(item) for item in formatted) <= 3000
