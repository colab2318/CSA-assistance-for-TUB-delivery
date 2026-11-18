"""PPTX read/write. Modifies notes only; preserves all visuals and existing notes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.presentation import Presentation as PresentationT
from pptx.slide import Slide, SlideLayout
from pptx.util import Inches, Pt

from .demo import DemoContent, DemoPlan, sanitize_customer_text
from .errors import PPTXReadError, PPTXWriteError
from .schema import SpeakerScript

SCRIPT_BEGIN = "--- Speaker Script ---"
DEMO_SCRIPT_BEGIN = "--- Demo Presenter Script ---"
SETUP_SCRIPT_BEGIN = "--- Demo Environment Setup Walkthrough ---"

_LIST_MARKER_RE = re.compile(
    r"^\s*(?:(?:[-*•])(?:\s+|$)|\d+(?:\.\d+)*[.)]?(?:\s+|$))+"
)
_URL_RE = re.compile(r"https://[^\s<>\"]+")

_SECTION_TITLES = frozenset({
    "azure retirements", "ai + machine learning", "analytics", "compute",
    "containers", "databases", "developer tools", "devops", "identity",
    "integration", "iot", "management and governance", "networking",
    "security", "storage", "web", "q&a",
})
_MANDATORY_TITLES = frozenset({"technical update briefing - azure", "thank you!"})


def _strip_list_marker(text: str) -> str:
    return _LIST_MARKER_RE.sub("", text).strip()


@dataclass(frozen=True)
class SlideRecord:
    index: int  # 1-based
    title: str
    body: str
    existing_notes: str  # full notes text, including any prior Speaker Script block
    source_urls: tuple[str, ...] = ()


def _official_source_url(value: str) -> str | None:
    url = value.strip().rstrip(".,);]}")
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme != "https":
        return None
    if (
        host == "learn.microsoft.com"
        or host == "azure.microsoft.com"
        or host.endswith(".microsoft.com")
    ):
        return url
    return None


def _shape_source_urls(shape: object) -> list[str]:
    urls: list[str] = []
    for child in getattr(shape, "shapes", ()):
        urls.extend(_shape_source_urls(child))
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        for paragraph in shape.text_frame.paragraphs:
            for run in paragraph.runs:
                address = run.hyperlink.address
                if address:
                    urls.append(address)
    try:
        address = shape.click_action.hyperlink.address
        if address:
            urls.append(address)
    except (AttributeError, TypeError, ValueError):
        pass
    return urls


def load_deck(path: Path) -> PresentationT:
    try:
        return Presentation(str(path))
    except Exception as e:  # pragma: no cover - python-pptx raises various
        raise PPTXReadError(f"failed to open deck at {path.name}") from e


def read_slide_sections(prs: PresentationT) -> dict[int, str]:
    """Return native PowerPoint section names keyed by 1-based slide index."""
    namespace = "http://schemas.microsoft.com/office/powerpoint/2010/main"
    try:
        root = ElementTree.fromstring(prs.part.blob)
    except ElementTree.ParseError as e:
        raise PPTXReadError("failed to parse PowerPoint section metadata") from e

    slide_index_by_id = {
        str(slide_id.id): index
        for index, slide_id in enumerate(prs.slides._sldIdLst, start=1)
    }
    sections: dict[int, str] = {}
    for section in root.findall(f".//{{{namespace}}}section"):
        name = (section.get("name") or "").strip()
        if not name:
            continue
        for slide_id in section.findall(
            f"./{{{namespace}}}sldIdLst/{{{namespace}}}sldId"
        ):
            index = slide_index_by_id.get(slide_id.get("id") or "")
            if index is not None:
                sections[index] = name
    return sections


def read_slides(prs: PresentationT) -> list[SlideRecord]:
    out: list[SlideRecord] = []
    for i, slide in enumerate(prs.slides, start=1):
        title = ""
        if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
            title = slide.shapes.title.text_frame.text or ""
        body_parts: list[str] = []
        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                t = shape.text_frame.text
                if t:
                    body_parts.append(t)
        notes = ""
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text or ""
        urls: list[str] = []
        for shape in slide.shapes:
            urls.extend(_shape_source_urls(shape))
        body = "\n".join(body_parts)
        urls.extend(_URL_RE.findall(f"{title}\n{body}\n{notes}"))
        official_urls = tuple(
            dict.fromkeys(
                official
                for url in urls
                if (official := _official_source_url(url)) is not None
            )
        )
        out.append(
            SlideRecord(
                index=i,
                title=title,
                body=body,
                existing_notes=notes,
                source_urls=official_urls,
            )
        )
    return out


def _strip_existing_script(notes: str) -> str:
    """Idempotency: remove any prior Speaker Script block while preserving original notes."""
    idx = notes.find(SCRIPT_BEGIN)
    if idx == -1:
        return notes
    # Remove the Speaker Script block (everything from marker to end). Trim trailing whitespace.
    return notes[:idx].rstrip()


def append_script(prs: PresentationT, slide_index: int, script: SpeakerScript) -> None:
    """Append a Speaker Script to slide notes, preserving any pre-existing notes.

    Section headers ('Customer-Facing Explanation:', 'Key Benefits:',
    'Practical Customer Example:') are written as bold runs so they stand out
    when the presenter is reading the notes pane.
    """
    try:
        slide = prs.slides[slide_index - 1]
        notes_tf = slide.notes_slide.notes_text_frame  # creates notes slide if missing
        current = _strip_existing_script(notes_tf.text or "")

        # Reset the notes frame and rebuild. Pre-existing notes are re-emitted as
        # plain paragraphs (their original formatting is already lost by the
        # round-trip through .text in _strip_existing_script).
        notes_tf.clear()
        first_para = notes_tf.paragraphs[0]

        def _add_para(text: str = "", *, bold: bool = False, first: bool = False):
            para = first_para if first else notes_tf.add_paragraph()
            if text:
                run = para.add_run()
                run.text = text
                if bold:
                    run.font.bold = True
            return para

        used_first = False
        if current:
            lines = current.split("\n")
            _add_para(lines[0], first=True)
            used_first = True
            for line in lines[1:]:
                _add_para(line)
            _add_para()  # blank separator before the script block

        _add_para(SCRIPT_BEGIN, first=not used_first)
        _add_para("Customer-Facing Explanation:", bold=True)
        _add_para(script.customer_facing_explanation)
        _add_para()
        _add_para("Key Benefits:", bold=True)
        for b in script.key_benefits:
            _add_para(f"- {b}")
        _add_para()
        _add_para("Practical Customer Example:", bold=True)
        _add_para(script.practical_customer_example)
    except Exception as e:
        raise PPTXWriteError(f"failed to write notes for slide {slide_index}") from e


def save_deck(prs: PresentationT, path: Path) -> None:
    try:
        prs.save(str(path))
    except Exception as e:
        raise PPTXWriteError(f"failed to save deck at {path.name}") from e


def set_slide_visibility(prs: PresentationT, slide_index: int, *, show: bool) -> None:
    """Mark a slide hidden (show=False) or visible (show=True) without touching its visuals.

    Per ECMA-376, hidden slides are encoded as ``<p:sld show="0">``. Removing the
    attribute (or setting it to "1") makes the slide visible again. This is what
    PowerPoint's "Hide Slide" command toggles.
    """
    try:
        elem = prs.slides[slide_index - 1].element
    except IndexError as e:
        raise PPTXWriteError(f"slide {slide_index} out of range") from e
    if show:
        if "show" in elem.attrib:
            del elem.attrib["show"]
    else:
        elem.set("show", "0")


def apply_slide_visibility(
    prs: PresentationT,
    slides: list[SlideRecord],
    *,
    hide_indices: set[int] | None,
) -> int:
    """Apply final topic choices with section-header and mandatory-slide protection.

    Section topics end at the next header, native section boundary, or mandatory
    slide. Without explicit hide choices, ordinary slides retain their visibility.
    """
    removed = hide_indices or set()
    native_sections = read_slide_sections(prs)
    required_visibility: dict[int, bool] = {}
    section_title: int | None = None
    section_name: str | None = None
    for slide in slides:
        title = " ".join(slide.title.split()).casefold()
        if not title:
            title = " ".join(slide.body.split()).casefold()
        native_section = native_sections.get(slide.index)
        if title in _MANDATORY_TITLES:
            required_visibility[slide.index] = True
            section_title = None
        elif title in _SECTION_TITLES:
            required_visibility[slide.index] = False
            section_title = slide.index
            section_name = native_section
        elif section_title is not None:
            if (
                section_name is not None and native_section is not None
                and native_section != section_name
            ):
                section_title = None
            elif slide.index not in removed:
                required_visibility[section_title] = True

    hidden = 0
    for slide in slides:
        if hide_indices is None and slide.index not in required_visibility:
            continue
        show = required_visibility.get(slide.index, slide.index not in removed)
        set_slide_visibility(prs, slide.index, show=show)
        if not show:
            hidden += 1
    return hidden


def _demo_layout(prs: PresentationT) -> SlideLayout:
    for layout in prs.slide_layouts:
        if layout.name.strip().casefold() == "demo content":
            return layout
    if len(prs.slide_layouts) > 5:
        return prs.slide_layouts[5]
    return prs.slide_layouts[0]


def _demo_title_layout(prs: PresentationT) -> tuple[SlideLayout, bool]:
    for layout in prs.slide_layouts:
        if layout.name.strip().casefold() == "demo topic slide":
            return layout, True
    if len(prs.slide_layouts) > 6:
        return prs.slide_layouts[6], False
    return prs.slide_layouts[0], False


def _add_title(slide: Slide, title: str) -> None:
    if slide.shapes.title is not None:
        slide.shapes.title.text = title
        title_frame = slide.shapes.title.text_frame
    else:
        box = slide.shapes.add_textbox(Inches(0.55), Inches(0.25), Inches(12.25), Inches(0.7))
        title_frame = box.text_frame
        title_frame.text = title
    paragraph = title_frame.paragraphs[0]
    paragraph.font.name = "Aptos Display"
    paragraph.font.size = Pt(26)
    paragraph.font.bold = True


DEMO_TOPIC_FONT = "Segoe UI Light"
DEMO_TOPIC_FONT_SIZE = Pt(36)


def _configure_demo_title_slide(
    prs: PresentationT,
    slide: Slide,
    topic_title: str,
    *,
    template_layout: bool,
) -> None:
    if template_layout and slide.shapes.title is not None:
        # Matches the human-authored Demo Topic Slide title box: just above the layout's
        # divider line and below its "Demo" label.
        title = slide.shapes.title
        title.left = Inches(0.71)
        title.top = Inches(5.56)
        title.width = Inches(12.46)
        title.height = Inches(1.29)
        frame = title.text_frame
        frame.clear()
        frame.word_wrap = True
        frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        frame.vertical_anchor = MSO_ANCHOR.BOTTOM
        frame.margin_left = 0
        frame.margin_right = 0
        frame.margin_top = 0
        frame.margin_bottom = 0
        paragraph = frame.paragraphs[0]
        paragraph.text = topic_title
        paragraph.line_spacing = 0.9
        paragraph.space_before = 0
        paragraph.space_after = 0
        paragraph.font.name = DEMO_TOPIC_FONT
        paragraph.font.size = DEMO_TOPIC_FONT_SIZE
        paragraph.font.color.rgb = RGBColor(255, 255, 255)  # type: ignore[no-untyped-call]
        return

    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(47, 56, 75)  # type: ignore[no-untyped-call]

    demo_box = slide.shapes.add_textbox(
        Inches(0.75), Inches(4.15), Inches(11.8), Inches(0.7)
    )
    demo_paragraph = demo_box.text_frame.paragraphs[0]
    demo_paragraph.text = "Demo"
    demo_paragraph.font.name = "Aptos Display"
    demo_paragraph.font.size = Pt(34)
    demo_paragraph.font.color.rgb = RGBColor(255, 255, 255)  # type: ignore[no-untyped-call]

    topic_box = slide.shapes.add_textbox(
        Inches(0.78), Inches(4.85), Inches(11.7), Inches(1.25)
    )
    topic_box.text_frame.word_wrap = True
    topic_paragraph = topic_box.text_frame.paragraphs[0]
    topic_paragraph.text = topic_title
    topic_paragraph.font.name = DEMO_TOPIC_FONT
    topic_paragraph.font.size = DEMO_TOPIC_FONT_SIZE
    topic_paragraph.font.color.rgb = RGBColor(255, 255, 255)  # type: ignore[no-untyped-call]

    line = slide.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT,
        Inches(0.65),
        Inches(6.15),
        Inches(12.65),
        Inches(6.15),
    )
    line.line.color.rgb = RGBColor(255, 255, 255)  # type: ignore[no-untyped-call]
    line.line.width = Pt(1)


def _append_demo_presenter_script(slide: Slide, content: DemoContent) -> None:
    notes_frame = slide.notes_slide.notes_text_frame
    notes_frame.clear()
    first = notes_frame.paragraphs[0]
    first.text = DEMO_SCRIPT_BEGIN
    first.font.bold = True

    def add_section(heading: str, items: list[str]) -> None:
        header = notes_frame.add_paragraph()
        header.text = heading
        header.font.bold = True
        for item in items:
            paragraph = notes_frame.add_paragraph()
            paragraph.text = item

    clean = sanitize_customer_text
    add_section("Demo title:", [clean(content.demo_title)])
    add_section("Objective:", [clean(content.objective)])
    add_section("Customer value and expected outcome:", [clean(content.customer_value)])
    add_section("Scenario or use case:", [clean(content.scenario)])
    add_section("Prerequisites:", [f"- {clean(item)}" for item in content.prerequisites])
    add_section(
        "Demo flow:",
        [f"{index}. {clean(item)}" for index, item in enumerate(content.demo_flow, 1)],
    )
    add_section(
        "Recommended talking points:",
        [f"- {clean(item)}" for item in content.talking_points],
    )
    add_section("Expected result:", [clean(content.expected_result)])
    add_section("Fallback approach:", [clean(content.fallback_approach)])


def _add_section_box(
    slide: Slide,
    *,
    left: float,
    top: float,
    width: float,
    height: float,
    sections: list[tuple[str, list[str]]],
    font_size: float,
) -> None:
    shape = slide.shapes.add_textbox(
        Inches(left), Inches(top), Inches(width), Inches(height)
    )
    shape.line.fill.background()
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.margin_left = Inches(0.08)
    frame.margin_right = Inches(0.08)
    frame.margin_top = Inches(0.04)
    frame.margin_bottom = Inches(0.04)
    frame.vertical_anchor = MSO_ANCHOR.TOP
    first = True
    for heading, items in sections:
        paragraph = frame.paragraphs[0] if first else frame.add_paragraph()
        first = False
        paragraph.text = heading
        paragraph.font.name = "Aptos"
        paragraph.font.size = Pt(font_size + 1)
        paragraph.font.bold = True
        paragraph.font.color.rgb = RGBColor(0, 120, 212)  # type: ignore[no-untyped-call]
        paragraph.space_before = Pt(4)
        paragraph.space_after = Pt(1)
        for item in items:
            p = frame.add_paragraph()
            numbered = item[:1].isdigit() and "." in item[:4]
            p.text = item if numbered else f"• {_strip_list_marker(item)}"
            p.level = 0
            p.font.name = "Aptos"
            p.font.size = Pt(font_size)
            p.font.color.rgb = RGBColor(235, 239, 246)  # type: ignore[no-untyped-call]
            p.space_after = Pt(1)


def _remove_unused_placeholders(slide: Slide) -> None:
    for placeholder in list(slide.placeholders):
        if placeholder == slide.shapes.title:
            continue
        element = placeholder.element
        element.getparent().remove(element)


def _setup_sections(content: DemoContent) -> tuple[
    list[tuple[str, list[str]]], list[tuple[str, list[str]]]
]:
    setup = content.setup

    def compact(items: list[str], limit: int) -> list[str]:
        compacted: list[str] = []
        for item in items:
            summary = _strip_list_marker(item).split(";", 1)[0].strip()
            if not summary:
                continue
            if len(summary) > 105:
                summary = summary[:102].rsplit(" ", 1)[0] + "..."
            compacted.append(summary)
            if len(compacted) == limit:
                break
        return compacted

    prerequisites, build_steps = _organized_setup_steps(content)

    left = [
        ("Prerequisites · checks & confirmations", compact(prerequisites, 6)),
        (
            "Build and configure",
            [
                f"{index}. {item}"
                for index, item in enumerate(compact(build_steps, 10), 1)
            ],
        ),
        ("Sample data / test resources", compact(setup.sample_data, 3)),
        ("Commands & portal navigation", compact(setup.commands_and_navigation, 3)),
    ]
    right = [
        ("Cost & cleanup", compact(setup.cost_and_cleanup, 3)),
        ("Reset after the demo", compact(setup.reset_steps, 3)),
        ("Troubleshooting", compact(setup.troubleshooting, 3)),
        ("Screenshot / alternate path", compact(setup.alternate_path, 2)),
    ]
    right.append(
        (
            f"Sources · last validated {setup.last_validated}",
            compact(
                setup.sources
                or ["No external source was available; validate against current docs."],
                2,
            ),
        )
    )
    return left, right


_CHECK_ACTION_PREFIXES = (
    "check ",
    "confirm ",
    "ensure ",
    "inspect ",
    "review ",
    "test ",
    "validate ",
    "verify ",
)


def _organized_setup_steps(content: DemoContent) -> tuple[list[str], list[str]]:
    setup = content.setup
    prerequisites = [
        clean
        for item in setup.required_access
        if (clean := _strip_list_marker(item))
    ]
    build_steps: list[str] = []
    for item in setup.environment_steps:
        clean = _strip_list_marker(item)
        if not clean:
            continue
        if clean.casefold().startswith(_CHECK_ACTION_PREFIXES):
            prerequisites.append(clean)
        else:
            build_steps.append(clean)
    prerequisites.extend(
        clean
        for item in setup.validation_steps
        if (clean := _strip_list_marker(item))
    )
    for item in setup.validation_required:
        clean = _strip_list_marker(item)
        if not clean:
            continue
        prerequisites.append(
            clean
            if clean.casefold().startswith("csa validation required:")
            else f"CSA VALIDATION REQUIRED: {clean}"
        )

    deduplicated: list[str] = []
    prior_word_sets: list[set[str]] = []
    seen: set[str] = set()
    for item in prerequisites:
        key = re.sub(r"\s+", " ", item).casefold()
        words = {
            word
            for word in re.findall(r"[a-z0-9]+", key)
            if len(word) > 3
        }
        if key in seen or (
            len(words) >= 5
            and any(
                len(words & prior) / min(len(words), len(prior)) >= 0.85
                for prior in prior_word_sets
                if len(prior) >= 5
            )
        ):
            continue
        seen.add(key)
        deduplicated.append(item)
        prior_word_sets.append(words)
    return deduplicated, build_steps


def _append_setup_walkthrough(slide: Slide, content: DemoContent) -> None:
    setup = content.setup
    prerequisites, build_steps = _organized_setup_steps(content)
    notes_frame = slide.notes_slide.notes_text_frame
    notes_frame.clear()
    first = notes_frame.paragraphs[0]
    first.text = SETUP_SCRIPT_BEGIN
    first.font.bold = True

    def add_section(
        heading: str,
        items: list[str],
        *,
        preserve_numbering: bool = False,
    ) -> None:
        notes_frame.add_paragraph()
        header = notes_frame.add_paragraph()
        header.text = heading
        header.font.bold = True
        for item in items:
            text = item if preserve_numbering else _strip_list_marker(item)
            if not text:
                continue
            paragraph = notes_frame.add_paragraph()
            paragraph.text = text

    add_section(
        "Prerequisites — complete all checks and confirmations before presenting:",
        prerequisites,
    )
    add_section(
        "Build and configure:",
        [
            f"{index}. {_strip_list_marker(item)}"
            for index, item in enumerate(build_steps, 1)
        ],
        preserve_numbering=True,
    )
    add_section("Sample data and test resources:", setup.sample_data)
    add_section(
        "Commands, portal navigation, and configuration values:",
        setup.commands_and_navigation,
    )
    add_section("Potential Azure cost and cleanup:", setup.cost_and_cleanup)
    add_section("Reset after the demo:", setup.reset_steps)
    add_section("Troubleshooting:", setup.troubleshooting)
    add_section("Screenshot and alternate demonstration path:", setup.alternate_path)
    add_section(
        f"Sources (last validated {setup.last_validated}):",
        setup.sources or ["No external source was available; validate against current docs."],
    )


def add_demo_slides(prs: PresentationT, plans: list[DemoPlan]) -> list[tuple[int, str]]:
    """Insert selected demo slides after their source update and return final indices."""
    created_ids: list[tuple[object, str]] = []
    original_slide_ids = list(prs.slides._sldIdLst)
    last_inserted_by_source: dict[int, object] = {}
    try:
        for plan in plans:
            if not plan.include_in_export:
                continue
            if plan.source_slide_index > len(original_slide_ids):
                raise PPTXWriteError(
                    f"source slide {plan.source_slide_index} out of range"
                )
            source_id = original_slide_ids[plan.source_slide_index - 1]
            new_ids: list[tuple[object, str]] = []
            if plan.mode in ("both", "visible"):
                layout, template_layout = _demo_title_layout(prs)
                slide = prs.slides.add_slide(layout)
                _configure_demo_title_slide(
                    prs,
                    slide,
                    plan.update_title,
                    template_layout=template_layout,
                )
                _append_demo_presenter_script(slide, plan.content)
                new_ids.append((prs.slides._sldIdLst[-1], "visible"))

            if plan.mode in ("both", "setup"):
                slide = prs.slides.add_slide(_demo_layout(prs))
                _add_title(slide, "CSA Demo Environment Setup – Presenter Only")
                _remove_unused_placeholders(slide)
                left, right = _setup_sections(plan.content)
                _add_section_box(
                    slide, left=0.45, top=1.4, width=6.3, height=5.7,
                    sections=left, font_size=10.5,
                )
                _add_section_box(
                    slide, left=6.75, top=1.4, width=6.1, height=5.7,
                    sections=right, font_size=10.5,
                )
                _append_setup_walkthrough(slide, plan.content)
                index = len(prs.slides)
                set_slide_visibility(prs, index, show=not plan.setup_hidden)
                new_ids.append((prs.slides._sldIdLst[-1], "setup"))

            slide_id_list = prs.slides._sldIdLst
            source_key = id(source_id)
            anchor = last_inserted_by_source.get(source_key, source_id)
            for new_id, kind in new_ids:
                slide_id_list.remove(new_id)
                anchor_index = list(slide_id_list).index(anchor)
                slide_id_list.insert(anchor_index + 1, new_id)
                anchor = new_id
                created_ids.append((new_id, kind))
            last_inserted_by_source[source_key] = anchor
    except Exception as exc:
        if isinstance(exc, PPTXWriteError):
            raise
        raise PPTXWriteError("failed to create demo slides") from exc
    final_positions = {
        id(slide_id): index
        for index, slide_id in enumerate(prs.slides._sldIdLst, start=1)
    }
    return [(final_positions[id(slide_id)], kind) for slide_id, kind in created_ids]
