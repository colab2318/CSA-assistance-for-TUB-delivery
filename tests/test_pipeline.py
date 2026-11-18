from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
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
from app.pptx_io import read_slides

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


@pytest.mark.parametrize("section_title", [
    "Azure Retirements", "AI + machine learning", "Analytics", "Compute",
    "Containers", "Databases", "Developer Tools", "DevOps", "Identity",
    "Integration", "IoT", "Management and Governance", "Networking",
    "Security", "Storage", "Web", "Q&A",
])
def test_run_retains_section_for_final_topics_and_always_retains_mandatory_slides(
    tmp_path: Path, section_title: str,
) -> None:
    source = tmp_path / "section.pptx"
    output = tmp_path / "kept.pptx"
    removed = tmp_path / "removed.pptx"
    titles = [
        "Technical Update Briefing - Azure", section_title,
        "Removed topic", "Kept topic", "Thank You!",
    ]
    original = Presentation()
    for index, title in enumerate(titles, start=1):
        slide = original.slides.add_slide(original.slide_layouts[5])
        slide.shapes.title.text = title
        slide.shapes.title.text_frame.paragraphs[0].font.bold = True
        if index in (1, 2, 5):
            slide.element.set("show", "0")
    original.save(str(source))
    source_bytes = source.read_bytes()
    # The existing reader materializes empty run properties when inspecting hyperlinks.
    read_slides(original)

    result = run(source, output, client=None, slide_filter={4}, hide_indices={1, 2, 3, 5})

    generated = Presentation(str(output))
    assert [
        slide.shapes.title.text
        for slide in generated.slides if slide.element.get("show") != "0"
    ] == [titles[0], titles[1], titles[3], titles[4]]
    assert [slide.slide_id for slide in generated.slides] == [
        slide.slide_id for slide in original.slides
    ]
    assert result.slides_processed == 1
    assert result.slides_skipped == 4
    assert source.read_bytes() == source_bytes
    for before, after in zip(original.slides, generated.slides, strict=True):
        original_xml = ElementTree.fromstring(before.element.xml)
        generated_xml = ElementTree.fromstring(after.element.xml)
        original_xml.attrib.pop("show", None)
        generated_xml.attrib.pop("show", None)
        assert ElementTree.tostring(generated_xml) == ElementTree.tostring(original_xml)

    run(output, removed, client=None, slide_filter=set(), hide_indices={1, 2, 3, 4, 5})
    assert [
        slide.shapes.title.text
        for slide in Presentation(str(removed)).slides if slide.element.get("show") != "0"
    ] == [titles[0], titles[4]]


def test_run_unhides_mandatory_slides_even_without_visibility_overrides(
    tiny_deck: Path, tmp_path: Path,
) -> None:
    original = Presentation(str(tiny_deck))
    for slide, title in zip(
        original.slides, ("Technical Update Briefing - Azure", "Thank You!"), strict=True,
    ):
        slide.shapes.title.text = title
        slide.element.set("show", "0")
    original.save(str(tiny_deck))
    output = tmp_path / "mandatory.pptx"

    result = run(tiny_deck, output, client=None, slide_filter=set())

    assert result.slides_processed == 0
    assert all(
        slide.element.get("show") != "0" for slide in Presentation(str(output)).slides
    )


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
