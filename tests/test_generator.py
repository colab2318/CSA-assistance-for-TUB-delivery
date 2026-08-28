from __future__ import annotations

import json

import pytest

from app.errors import GenerationError
from app.generator import (
    SlideContext,
    fallback,
    generate,
    generate_with_fallback,
)
from app.style_index import StyleExemplar


VALID_PAYLOAD = {
    "customer_facing_explanation": "Sentence one. Sentence two.",
    "key_benefits": ["Benefit one.", "Benefit two.", "Benefit three."],
    "practical_customer_example": "A retail customer adopts this in one region.",
}


class FakeClient:
    """Returns scripted responses on each call. Tracks invocations for assertions."""

    def __init__(self, responses: list[str | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str, *, temperature: float = 0.3) -> str:
        self.calls.append((system, user))
        if not self._responses:
            raise AssertionError("FakeClient ran out of scripted responses")
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _ctx() -> SlideContext:
    return SlideContext(title="Sample Update", body="Body text", existing_notes="", customer_context="")


def test_generate_succeeds_first_try() -> None:
    client = FakeClient([json.dumps(VALID_PAYLOAD)])
    out = generate(client, _ctx(), [])
    assert out.key_benefits == VALID_PAYLOAD["key_benefits"]
    assert len(client.calls) == 1


def test_generate_retries_with_validator_feedback_then_succeeds() -> None:
    bad = json.dumps({**VALID_PAYLOAD, "key_benefits": ["only-one"]})  # < 3 bullets
    good = json.dumps(VALID_PAYLOAD)
    client = FakeClient([bad, good])
    out = generate(client, _ctx(), [])
    assert out.customer_facing_explanation.startswith("Sentence one")
    assert len(client.calls) == 2
    # Second attempt user prompt must include validator feedback marker.
    assert "PREVIOUS_ATTEMPT_ERROR" in client.calls[1][1]


def test_generate_exhausts_attempts_and_raises() -> None:
    bad = json.dumps({**VALID_PAYLOAD, "key_benefits": ["only-one"]})
    client = FakeClient([bad, bad, bad])
    with pytest.raises(GenerationError):
        generate(client, _ctx(), [])
    assert len(client.calls) == 3


def test_generate_handles_invalid_json() -> None:
    client = FakeClient(["not-json", "still not json", "{bad"])
    with pytest.raises(GenerationError):
        generate(client, _ctx(), [])


def test_generate_propagates_llm_call_failure_after_retries() -> None:
    client = FakeClient([GenerationError("boom"), GenerationError("boom"), GenerationError("boom")])
    with pytest.raises(GenerationError):
        generate(client, _ctx(), [])


def test_fallback_is_valid_speaker_script() -> None:
    s = fallback(_ctx())
    block = s.render()
    assert "--- Speaker Script ---" in block


def test_generate_with_fallback_returns_degraded_on_failure() -> None:
    client = FakeClient([GenerationError("x"), GenerationError("x"), GenerationError("x")])
    script, degraded = generate_with_fallback(client, _ctx(), [])
    assert degraded is True
    assert "--- Speaker Script ---" in script.render()


def test_generate_with_fallback_returns_normal_on_success() -> None:
    client = FakeClient([json.dumps(VALID_PAYLOAD)])
    script, degraded = generate_with_fallback(client, _ctx(), [])
    assert degraded is False
    assert script.key_benefits == VALID_PAYLOAD["key_benefits"]


def test_generate_rejects_verbatim_overlap_then_succeeds() -> None:
    # Build a payload that copies a 9+ word run from the exemplar.
    overlap_phrase = "this update helps you ship clusters faster without losing flexibility"
    bad_payload = {
        "customer_facing_explanation": f"Quick intro. {overlap_phrase} every day.",
        "key_benefits": ["Benefit one.", "Benefit two.", "Benefit three."],
        "practical_customer_example": "A retail customer adopts this in one region.",
    }
    good = json.dumps(VALID_PAYLOAD)
    client = FakeClient([json.dumps(bad_payload), good])
    exemplar = StyleExemplar(deck="d", slide_title="t", speaker_script=overlap_phrase)
    out = generate(client, _ctx(), [exemplar])
    assert out.customer_facing_explanation.startswith("Sentence one")
    assert len(client.calls) == 2
    assert "verbatim" in client.calls[1][1].lower() or "8 consecutive words" in client.calls[1][1]
