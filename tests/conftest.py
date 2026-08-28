"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest
from pptx import Presentation


@pytest.fixture
def tiny_deck(tmp_path: Path) -> Path:
    """Build a minimal 2-slide PPTX fixture on the fly (no real customer content)."""
    prs = Presentation()
    layout = prs.slide_layouts[5]  # title only
    s1 = prs.slides.add_slide(layout)
    s1.shapes.title.text = "Sample Update One"
    s1.notes_slide.notes_text_frame.text = "Pre-existing presenter note for slide 1."
    s2 = prs.slides.add_slide(layout)
    s2.shapes.title.text = "Sample Update Two"
    out = tmp_path / "tiny.pptx"
    prs.save(str(out))
    return out
