from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from pptx import Presentation

from app.style_index import (
    StyleExemplar,
    StyleIndex,
    build_or_load_index,
    find_verbatim_overlap,
)


class FakeEmbedder:
    """Hash-based deterministic embedder; identical text -> identical vector."""

    def __init__(self, dim: int = 16) -> None:
        self.dim = dim
        self.calls = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        out = []
        for t in texts:
            h = hashlib.sha256(t.encode("utf-8")).digest()
            vec = [(h[i % len(h)] / 255.0) - 0.5 for i in range(self.dim)]
            # bias one dimension by the first 32 chars so similar texts cluster
            seed = sum(ord(c) for c in t[:32]) / 1000.0
            vec[0] += seed
            out.append(vec)
        return out


def _make_style_deck(path: Path, slides: list[tuple[str, str, str]]) -> Path:
    """Create a PPTX with (title, body, notes) per slide."""
    prs = Presentation()
    layout = prs.slide_layouts[5]
    for title, body, notes in slides:
        s = prs.slides.add_slide(layout)
        s.shapes.title.text = title
        if body:
            # add a body text box
            from pptx.util import Inches
            tx = s.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(2))
            tx.text_frame.text = body
        if notes:
            s.notes_slide.notes_text_frame.text = notes
    prs.save(str(path))
    return path


@pytest.fixture
def style_dir(tmp_path: Path) -> Path:
    d = tmp_path / "style"
    d.mkdir()
    _make_style_deck(
        d / "2026_03 - Azure-Technical Update Briefing.pptx",
        [
            ("AKS Automatic", "Managed AKS option", "AKS Automatic helps you ship clusters faster without losing flexibility."),
            ("Azure OpenAI GA", "GPT-5 announced", "Azure OpenAI lets customers run advanced models with enterprise controls."),
        ],
    )
    _make_style_deck(
        d / "2026_05 - Azure-Technical Update Briefing.pptx",
        [
            ("Cosmos DB updates", "Vector search GA", "Cosmos DB reduces latency for vector workloads at global scale."),
        ],
    )
    return d


def test_index_extracts_only_slides_with_notes(tmp_path: Path, style_dir: Path) -> None:
    embedder = FakeEmbedder()
    idx = StyleIndex(tmp_path / "style.sqlite")
    idx.index_dir(style_dir, embedder)
    rows = idx._conn.execute("SELECT COUNT(*) FROM entries").fetchone()
    assert rows[0] == 3  # all three notes-bearing slides


def test_index_skips_unchanged_decks(tmp_path: Path, style_dir: Path) -> None:
    embedder = FakeEmbedder()
    idx = StyleIndex(tmp_path / "style.sqlite")
    idx.index_dir(style_dir, embedder)
    first_calls = embedder.calls
    idx.index_dir(style_dir, embedder)  # second pass — nothing changed
    assert embedder.calls == first_calls


def test_top_k_returns_most_similar_first(tmp_path: Path, style_dir: Path) -> None:
    embedder = FakeEmbedder()
    idx = StyleIndex(tmp_path / "style.sqlite")
    idx.index_dir(style_dir, embedder)
    results = idx.top_k("AKS Automatic\nManaged AKS option", embedder, k=3)
    assert len(results) == 3
    assert "AKS Automatic" in results[0].slide_title
    assert results[0].similarity >= results[1].similarity >= results[2].similarity


def test_top_k_empty_index_returns_empty(tmp_path: Path) -> None:
    embedder = FakeEmbedder()
    idx = StyleIndex(tmp_path / "empty.sqlite")
    assert idx.top_k("anything", embedder) == []


def test_build_or_load_index_no_embedder(tmp_path: Path) -> None:
    idx = build_or_load_index(tmp_path, embedder=None, cache_path=tmp_path / "c.sqlite")
    assert idx is not None
    assert idx.top_k("x", FakeEmbedder()) == []


def test_find_verbatim_overlap_detects_long_copy() -> None:
    ex = StyleExemplar(deck="d", slide_title="t",
                       speaker_script="this update helps you ship clusters faster without losing flexibility every day")
    gen = "Some intro. This update helps you ship clusters faster without losing flexibility every day for sure."
    assert find_verbatim_overlap(gen, [ex]) is not None


def test_find_verbatim_overlap_allows_short_copy() -> None:
    ex = StyleExemplar(deck="d", slide_title="t",
                       speaker_script="helps you ship clusters faster")
    gen = "Today we will see how this helps you ship clusters."
    assert find_verbatim_overlap(gen, [ex]) is None
