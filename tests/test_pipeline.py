from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.errors import GenerationError
from app.pipeline import run

VALID_PAYLOAD = {
    "customer_facing_explanation": "Sentence one. Sentence two.",
    "key_benefits": ["Benefit one.", "Benefit two.", "Benefit three."],
    "practical_customer_example": "A customer adopts this in one region.",
}


class StubClient:
    def __init__(self, payload: dict[str, Any] | Exception = VALID_PAYLOAD) -> None:
        self.payload = payload
        self.calls = 0

    def complete_json(self, system: str, user: str, *, temperature: float = 0.3) -> str:
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return json.dumps(self.payload)


def test_run_offline_uses_fallback(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    res = run(tiny_deck, out, client=None)
    assert out.exists()
    assert res.slides_total == 2
    assert res.slides_processed == 2
    assert res.slides_degraded == 2  # offline -> all degraded


def test_run_with_client_processes_all(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    client = StubClient()
    res = run(tiny_deck, out, client=client)
    assert res.slides_processed == 2
    assert res.slides_degraded == 0
    assert client.calls == 2


def test_run_slide_filter_skips_unselected(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    client = StubClient()
    res = run(tiny_deck, out, client=client, slide_filter={1})
    assert res.slides_processed == 1
    assert res.slides_skipped == 1
    assert client.calls == 1


def test_run_continues_past_failure_using_fallback(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pptx"
    client = StubClient(payload=GenerationError("boom"))
    res = run(tiny_deck, out, client=client)
    # generate_with_fallback should mark all degraded but still process
    assert res.slides_processed == 2
    assert res.slides_degraded == 2
    assert res.errors == []
