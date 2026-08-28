from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schema import SpeakerScript


def _ok() -> SpeakerScript:
    return SpeakerScript(
        customer_facing_explanation="This is sentence one. This is sentence two.",
        key_benefits=["Reduces cost.", "Improves reliability.", "Simplifies operations."],
        practical_customer_example="A retail customer running AKS adopts this in one region.",
    )


def test_valid_script_renders_block() -> None:
    s = _ok()
    block = s.render()
    assert block.startswith("--- Speaker Script ---")
    assert "Customer-Facing Explanation:" in block
    assert "Key Benefits:" in block
    assert "Practical Customer Example:" in block
    assert "- Reduces cost." in block


def test_explanation_too_few_sentences() -> None:
    with pytest.raises(ValidationError):
        SpeakerScript(
            customer_facing_explanation="Only one sentence.",
            key_benefits=["a.", "b.", "c."],
            practical_customer_example="One sentence example.",
        )


def test_bullets_min_three() -> None:
    with pytest.raises(ValidationError):
        SpeakerScript(
            customer_facing_explanation="Two. Sentences.",
            key_benefits=["a.", "b."],
            practical_customer_example="Example.",
        )


def test_banned_term_rejected() -> None:
    with pytest.raises(ValidationError):
        SpeakerScript(
            customer_facing_explanation="This is revolutionary. It changes everything.",
            key_benefits=["a.", "b.", "c."],
            practical_customer_example="Example.",
        )


def test_bullet_word_cap() -> None:
    long = " ".join(["word"] * 30) + "."
    with pytest.raises(ValidationError):
        SpeakerScript(
            customer_facing_explanation="Two. Sentences.",
            key_benefits=[long, "b.", "c."],
            practical_customer_example="Example.",
        )
