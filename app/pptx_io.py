"""PPTX read/write. Modifies notes only; preserves all visuals and existing notes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pptx import Presentation
from pptx.presentation import Presentation as PresentationT

from .errors import PPTXReadError, PPTXWriteError
from .schema import SpeakerScript

SCRIPT_BEGIN = "--- Speaker Script ---"


@dataclass(frozen=True)
class SlideRecord:
    index: int  # 1-based
    title: str
    body: str
    existing_notes: str  # full notes text, including any prior Speaker Script block


def load_deck(path: Path) -> PresentationT:
    try:
        return Presentation(str(path))
    except Exception as e:  # pragma: no cover - python-pptx raises various
        raise PPTXReadError(f"failed to open deck at {path.name}") from e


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
        out.append(SlideRecord(index=i, title=title, body="\n".join(body_parts), existing_notes=notes))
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
