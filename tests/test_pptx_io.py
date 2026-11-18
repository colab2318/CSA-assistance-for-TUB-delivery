from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

from pptx import Presentation
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.util import Inches, Pt

from app.demo import DemoPlan, fallback_demo
from app.pptx_io import (
    DEMO_SCRIPT_BEGIN,
    SCRIPT_BEGIN,
    SETUP_SCRIPT_BEGIN,
    add_demo_slides,
    append_script,
    apply_slide_visibility,
    load_deck,
    read_slide_sections,
    read_slides,
    save_deck,
)
from app.schema import SpeakerScript


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _script() -> SpeakerScript:
    return SpeakerScript(
        customer_facing_explanation="Sentence one. Sentence two.",
        key_benefits=["Benefit one.", "Benefit two.", "Benefit three."],
        practical_customer_example="A sample customer adopts this.",
    )


def test_original_unchanged_and_output_has_script(tiny_deck: Path, tmp_path: Path) -> None:
    original_hash = _sha(tiny_deck)
    out = tmp_path / "out.pptx"

    prs = load_deck(tiny_deck)
    for s in read_slides(prs):
        append_script(prs, s.index, _script())
    save_deck(prs, out)

    assert _sha(tiny_deck) == original_hash, "input deck must not be modified"
    assert out.exists()

    prs2 = load_deck(out)
    for s in read_slides(prs2):
        assert SCRIPT_BEGIN in s.existing_notes


def test_existing_notes_preserved(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    prs = load_deck(tiny_deck)
    append_script(prs, 1, _script())
    save_deck(prs, out)

    prs2 = load_deck(out)
    notes_slide_1 = read_slides(prs2)[0].existing_notes
    assert "Pre-existing presenter note for slide 1." in notes_slide_1
    assert notes_slide_1.index("Pre-existing") < notes_slide_1.index(SCRIPT_BEGIN)


def test_read_slides_collects_official_hyperlinks(tiny_deck: Path) -> None:
    prs = load_deck(tiny_deck)
    shape = prs.slides[0].shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(1))
    run = shape.text_frame.paragraphs[0].add_run()
    run.text = "Official documentation"
    run.hyperlink.address = (
        "https://learn.microsoft.com/en-us/azure/example-service/configure"
    )

    slide = read_slides(prs)[0]

    assert slide.source_urls == (
        "https://learn.microsoft.com/en-us/azure/example-service/configure",
    )


def test_read_slide_sections_returns_native_powerpoint_categories(
    tiny_deck: Path,
) -> None:
    prs = load_deck(tiny_deck)
    slide_ids = [str(slide_id.id) for slide_id in prs.slides._sldIdLst]
    xml = f"""
    <p:presentation
        xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
        xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">
      <p:extLst>
        <p:ext>
          <p14:sectionLst>
            <p14:section name="AI + machine learning">
              <p14:sldIdLst><p14:sldId id="{slide_ids[0]}" /></p14:sldIdLst>
            </p14:section>
            <p14:section name="Networking">
              <p14:sldIdLst><p14:sldId id="{slide_ids[1]}" /></p14:sldIdLst>
            </p14:section>
          </p14:sectionLst>
        </p:ext>
      </p:extLst>
    </p:presentation>
    """.encode()
    presentation = SimpleNamespace(
        part=SimpleNamespace(blob=xml),
        slides=prs.slides,
    )

    assert read_slide_sections(presentation) == {
        1: "AI + machine learning",
        2: "Networking",
    }


def test_idempotent_no_duplicate_blocks(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    prs = load_deck(tiny_deck)
    append_script(prs, 1, _script())
    append_script(prs, 1, _script())  # second pass should replace, not stack
    save_deck(prs, out)

    notes = read_slides(load_deck(out))[0].existing_notes
    assert notes.count(SCRIPT_BEGIN) == 1


def test_header_topics_stop_at_native_boundaries_and_mandatory_closing() -> None:
    prs = Presentation()
    for title in (" Compute\n", "Removed topic", "Other topic", "Q&A", "Thank You!", ""):
        prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = title
    ids = [str(slide.slide_id) for slide in prs.slides]
    xml = f"""
    <p:presentation
        xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
        xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">
      <p:extLst><p:ext><p14:sectionLst>
        <p14:section name="Compute"><p14:sldIdLst>
          <p14:sldId id="{ids[0]}" /><p14:sldId id="{ids[1]}" />
        </p14:sldIdLst></p14:section>
        <p14:section name="Other"><p14:sldIdLst>
          <p14:sldId id="{ids[2]}" />
        </p14:sldIdLst></p14:section>
        <p14:section name="End"><p14:sldIdLst>
          <p14:sldId id="{ids[3]}" /><p14:sldId id="{ids[4]}" />
          <p14:sldId id="{ids[5]}" />
        </p14:sldIdLst></p14:section>
      </p14:sectionLst></p:ext></p:extLst>
    </p:presentation>
    """.encode()
    presentation = SimpleNamespace(part=SimpleNamespace(blob=xml), slides=prs.slides)

    apply_slide_visibility(presentation, read_slides(prs), hide_indices={1, 2, 4, 5})

    assert [
        index for index, slide in enumerate(prs.slides, start=1)
        if slide.element.get("show") != "0"
    ] == [3, 5, 6]


def test_add_demo_pair_hides_setup_and_redacts_customer_slide(
    tiny_deck: Path, tmp_path: Path
) -> None:
    out = tmp_path / "demo.pptx"
    content = fallback_demo("Sample Update One")
    content.objective = (
        "Show subscription_id=11111111-1111-1111-1111-111111111111 "
        "without exposing password=SuperSecret."
    )
    content.setup.environment_steps = [
        "1. Read the current Microsoft documentation.",
        "2. 2. Open the Azure portal.",
        "3.1. Select the documented service.",
        "4. Configure the required fields.",
        "5. Validate the result.",
    ]
    content.setup.validation_steps = ["Confirm the demo identity can complete the flow."]
    content.setup.validation_required = [
        "8.",
        "Verify feature availability in the CSA tenant.",
    ]
    content.setup.required_access.extend(
        [
            "3.",
            "4",
            "Confirm the required Azure subscription, licenses, service availability, and "
            "roles against current Microsoft documentation before building the lab.",
        ]
    )
    plan = DemoPlan(
        update_title=content.update_title,
        source_slide_index=1,
        content=content,
    )
    prs = load_deck(tiny_deck)

    created = add_demo_slides(prs, [plan])
    save_deck(prs, out)

    assert created == [(2, "visible"), (3, "setup")]
    generated = load_deck(out)
    records = read_slides(generated)
    assert records[1].title == ""
    assert "Demo" in records[1].body
    assert "Sample Update One" in records[1].body
    assert records[2].title == "CSA Demo Environment Setup – Presenter Only"
    assert generated.slides[2].element.get("show") == "0"
    assert len(generated.slides[2].placeholders) == 1
    assert SETUP_SCRIPT_BEGIN in records[2].existing_notes
    assert "Prerequisites — complete all checks and confirmations" in (
        records[2].existing_notes
    )
    assert "\n\nPrerequisites — complete all checks and confirmations" in (
        records[2].existing_notes
    )
    assert "\n\nBuild and configure:" in records[2].existing_notes
    assert "\n\nSample data and test resources:" in records[2].existing_notes
    assert "Build and configure:" in records[2].existing_notes
    assert "Potential Azure cost and cleanup:" in records[2].existing_notes
    assert "Validate the result." in records[2].existing_notes
    assert "5. Validate the result." not in records[2].existing_notes
    assert "Confirm the demo identity can complete the flow." in (
        records[2].existing_notes
    )
    assert "CSA VALIDATION REQUIRED: Verify feature availability" in (
        records[2].existing_notes
    )
    assert "\n3.\n" not in records[2].existing_notes
    assert "\n4\n" not in records[2].existing_notes
    assert "\n8.\n" not in records[2].existing_notes
    assert "1. 1." not in records[2].body
    assert "2. 2." not in records[2].body
    assert "2. Open the Azure portal." in records[2].body
    assert "2. 2." not in records[2].existing_notes
    assert "Objective" not in records[1].body
    assert DEMO_SCRIPT_BEGIN in records[1].existing_notes
    assert "Objective:" in records[1].existing_notes
    assert "Demo flow:" in records[1].existing_notes
    assert "SuperSecret" not in records[1].existing_notes
    assert "11111111-1111-1111-1111-111111111111" not in records[1].existing_notes
    assert records[3].title == "Sample Update Two"


def test_setup_only_can_be_unhidden(tiny_deck: Path) -> None:
    content = fallback_demo("Sample Update Two")
    plan = DemoPlan(
        update_title=content.update_title,
        source_slide_index=2,
        mode="setup",
        setup_hidden=False,
        content=content,
    )
    prs = load_deck(tiny_deck)

    created = add_demo_slides(prs, [plan])

    assert created == [(3, "setup")]
    assert prs.slides[2].element.get("show") is None


def test_demo_topic_layout_constrains_long_title() -> None:
    prs = Presentation()
    prs.slide_layouts[0].name = "Demo Topic Slide"
    source = prs.slides.add_slide(prs.slide_layouts[5])
    source.shapes.title.text = "Source update"
    update_title = (
        "Public Preview: Document PII playground sample in Microsoft Foundry NextGen"
    )
    content = fallback_demo(update_title)
    plan = DemoPlan(
        update_title=update_title,
        source_slide_index=1,
        mode="visible",
        content=content,
    )

    created = add_demo_slides(prs, [plan])

    assert created == [(2, "visible")]
    title = prs.slides[1].shapes.title
    assert title is not None
    assert title.top == Inches(5.56)
    assert title.height == Inches(1.29)
    assert title.text_frame.auto_size == MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    assert title.text_frame.vertical_anchor == MSO_ANCHOR.BOTTOM
    assert title.text_frame.paragraphs[0].font.name == "Segoe UI Light"
    assert title.text_frame.paragraphs[0].font.size == Pt(36)


def test_demo_topic_fallback_layout_uses_segoe_ui_light_36() -> None:
    prs = Presentation()
    source = prs.slides.add_slide(prs.slide_layouts[5])
    source.shapes.title.text = "Source update"
    plan = DemoPlan(
        update_title="Example update",
        source_slide_index=1,
        mode="visible",
        content=fallback_demo("Example update"),
    )

    add_demo_slides(prs, [plan])

    topic = next(
        shape
        for shape in prs.slides[1].shapes
        if shape.has_text_frame and shape.text_frame.text == "Example update"
    )
    font = topic.text_frame.paragraphs[0].font
    assert font.name == "Segoe UI Light"
    assert font.size == Pt(36)