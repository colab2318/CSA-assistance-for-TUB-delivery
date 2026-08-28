from __future__ import annotations

import hashlib
from pathlib import Path

from app.pptx_io import SCRIPT_BEGIN, append_script, load_deck, read_slides, save_deck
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


def test_idempotent_no_duplicate_blocks(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    prs = load_deck(tiny_deck)
    append_script(prs, 1, _script())
    append_script(prs, 1, _script())  # second pass should replace, not stack
    save_deck(prs, out)

    notes = read_slides(load_deck(out))[0].existing_notes
    assert notes.count(SCRIPT_BEGIN) == 1
