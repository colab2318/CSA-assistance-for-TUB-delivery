from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pptx import Presentation

from app.azure_updates import AzureUpdate, UpdatesIndex
from app.demo import DemoPlan, fallback_demo
from app.errors import GenerationError
from app.pipeline import (
    _azure_update_context,
    _batch_embed_queries,
    _compose_customer_context,
    _workers,
    run,
)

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


class StubEmbedder:
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(texts)
        return [[float(index)] for index, _ in enumerate(texts)]


class StubStyleIndex:
    def __init__(self) -> None:
        self.queries: list[list[float]] = []

    def top_k_for_vector(self, vector: list[float]) -> list[Any]:
        self.queries.append(vector)
        return []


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


def test_run_appends_demo_pair_without_changing_processing_counts(
    tiny_deck: Path, tmp_path: Path
) -> None:
    out = tmp_path / "with-demo.pptx"
    content = fallback_demo("Sample Update One")
    plan = DemoPlan(
        update_title=content.update_title,
        source_slide_index=1,
        content=content,
    )

    result = run(tiny_deck, out, client=None, demo_plans=[plan])

    generated = Presentation(str(out))
    assert result.slides_total == 2
    assert result.slides_processed == 2
    assert len(generated.slides) == 4
    assert generated.slides[2].element.get("show") == "0"


def test_pipeline_helpers_batch_and_ground_updates(
    monkeypatch: Any,
) -> None:
    monkeypatch.delenv("TUB_GENERATE_WORKERS", raising=False)
    assert _workers() == 8
    monkeypatch.setenv("TUB_GENERATE_WORKERS", "100")
    assert _workers() == 32
    monkeypatch.setenv("TUB_GENERATE_WORKERS", "invalid")
    assert _workers() == 8

    embedder = StubEmbedder()
    vectors = _batch_embed_queries(embedder, ["one", "two"])
    assert vectors == [[0.0], [1.0]]
    assert embedder.batches == [["one", "two"]]

    update = AzureUpdate(
        id="1",
        title="Azure Example Update",
        status="Public Preview",
        description="Official capability description.",
        ga_date="",
        preview_date="2026-10-01",
        disclosure_date="",
        url="https://azure.microsoft.com/updates/?id=1",
    )
    index = UpdatesIndex.build([update])
    context = _azure_update_context(
        2,
        "Generic slide title",
        {2: "Azure Example Update"},
        index,
    )
    assert "Official capability description" in context
    assert _azure_update_context(1, "", None, index) == ""
    assert _azure_update_context(1, "Anything", None, None) == ""
    assert _compose_customer_context("global", "") == "global"
    assert _compose_customer_context("global", "2 AKS clusters").startswith(
        "Highly relevant to this slide's topic"
    )


def test_run_uses_batched_style_queries(tiny_deck: Path, tmp_path: Path) -> None:
    out = tmp_path / "styled.pptx"
    embedder = StubEmbedder()
    style_index = StubStyleIndex()

    result = run(
        tiny_deck,
        out,
        client=StubClient(),
        embedder=embedder,  # type: ignore[arg-type]
        style_index=style_index,  # type: ignore[arg-type]
    )

    assert result.slides_processed == 2
    assert len(embedder.batches) == 1
    assert len(style_index.queries) == 2
