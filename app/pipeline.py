"""Pipeline orchestration. Reads a deck, generates Speaker Scripts via the LLM, writes new deck."""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .azure_updates import UpdatesIndex, format_for_prompt
from .demo import DemoPlan
from .errors import TUBAssistantError
from .generator import ChatClient, SlideContext, fallback, generate_with_fallback
from .pptx_io import (
    add_demo_slides,
    append_script,
    load_deck,
    read_slides,
    save_deck,
    set_slide_visibility,
)
from .style_index import EmbeddingsClient, StyleExemplar, StyleIndex

log = logging.getLogger(__name__)

# How many slides to generate in parallel. AOAI throughput permitting, this is
# the dominant lever for runtime on large decks (300+ slides).
DEFAULT_GENERATE_WORKERS = 8
# How many query strings to embed in a single AOAI embeddings call.
QUERY_EMBED_BATCH = 64


def _workers() -> int:
    raw = os.getenv("TUB_GENERATE_WORKERS", "").strip()
    if not raw:
        return DEFAULT_GENERATE_WORKERS
    try:
        n = int(raw)
        return max(1, min(n, 32))
    except ValueError:
        return DEFAULT_GENERATE_WORKERS


@dataclass
class RunResult:
    deck_in: Path
    deck_out: Path
    slides_total: int = 0
    slides_processed: int = 0
    slides_degraded: int = 0
    slides_skipped: int = 0
    errors: list[str] = field(default_factory=list)


def _batch_embed_queries(
    embedder: EmbeddingsClient, queries: list[str]
) -> list[list[float]]:
    """Embed all per-slide query strings in batches. Returns one vector per query."""
    out: list[list[float]] = []
    for i in range(0, len(queries), QUERY_EMBED_BATCH):
        out.extend(embedder.embed(queries[i : i + QUERY_EMBED_BATCH]))
    return out


def _azure_update_context(
    slide_idx: int,
    slide_title: str,
    title_by_slide: dict[int, str] | None,
    index: UpdatesIndex | None,
) -> str:
    """Look up the Azure Updates entry for this slide and render it for the prompt.

    Tries the TOC update title first, falls back to the slide title. Returns an
    empty string when no match is found or no index is provided.
    """
    if index is None:
        return ""
    candidates: list[str] = []
    if title_by_slide:
        t = title_by_slide.get(slide_idx)
        if t:
            candidates.append(t)
    if slide_title:
        candidates.append(slide_title)
    for t in candidates:
        u = index.lookup(t)
        if u is not None:
            return format_for_prompt(u)
    return ""


def _compose_customer_context(global_ctx: str, relevant: str) -> str:
    """Prepend a per-slide 'highly relevant' hint to the global customer context.

    The hint is what makes the LLM actually weave the customer's estate into the
    Practical Customer Example. The global summary stays as fallback context.
    """
    relevant = (relevant or "").strip()
    if not relevant:
        return global_ctx
    prefix = f"Highly relevant to this slide's topic: {relevant}."
    return f"{prefix} {global_ctx}".strip()


def run(
    deck_in: Path,
    deck_out: Path,
    *,
    client: ChatClient | None,
    slide_filter: set[int] | None = None,
    customer_context: str = "",
    style_index: StyleIndex | None = None,
    embedder: EmbeddingsClient | None = None,
    update_title_by_slide: dict[int, str] | None = None,
    updates_index: UpdatesIndex | None = None,
    relevance_by_slide: dict[int, str] | None = None,
    hide_indices: set[int] | None = None,
    demo_plans: list[DemoPlan] | None = None,
) -> RunResult:
    """Generate Speaker Scripts for kept slides and write a new deck.

    Scales to large decks (300+ slides) by:
      * batching all per-slide style-query embeddings into a few AOAI calls, and
      * fanning out generation across a thread pool (TUB_GENERATE_WORKERS).
    PPTX writes are serialized on the main thread (python-pptx is not thread-safe).
    """
    prs = load_deck(deck_in)
    slides = read_slides(prs)
    result = RunResult(deck_in=deck_in, deck_out=deck_out, slides_total=len(slides))

    kept = [s for s in slides if slide_filter is None or s.index in slide_filter]
    result.slides_skipped = len(slides) - len(kept)

    # Pre-embed all per-slide style queries in a few batched calls.
    exemplars_by_idx: dict[int, list[StyleExemplar]] = {}
    if client is not None and style_index is not None and embedder is not None and kept:
        queries = [f"{s.title}\n{s.body[:600]}" for s in kept]
        try:
            qvecs = _batch_embed_queries(embedder, queries)
            for s, qv in zip(kept, qvecs):
                try:
                    exemplars_by_idx[s.index] = style_index.top_k_for_vector(qv)
                except Exception as e:  # never let style retrieval fail a slide
                    log.warning("style retrieval failed for slide %d: %s", s.index, type(e).__name__)
        except Exception as e:  # batch embed failed -> continue without exemplars
            log.warning("batch query embedding failed: %s", type(e).__name__)

    def _gen_one(s) -> tuple[int, str, object | None, bool, str | None]:
        per_slide_ctx = _compose_customer_context(
            customer_context,
            (relevance_by_slide or {}).get(s.index, ""),
        )
        upd_title = (update_title_by_slide or {}).get(s.index, "") or ""
        ctx = SlideContext(
            title=s.title,
            body=s.body,
            existing_notes=s.existing_notes,
            customer_context=per_slide_ctx,
            update_title=upd_title,
            azure_update_context=_azure_update_context(
                s.index, s.title, update_title_by_slide, updates_index
            ),
        )
        try:
            if client is None:
                return s.index, s.title, fallback(ctx), True, None
            exemplars = exemplars_by_idx.get(s.index, [])
            script, degraded = generate_with_fallback(client, ctx, exemplars)
            return s.index, s.title, script, degraded, None
        except TUBAssistantError as e:
            return s.index, s.title, None, False, f"slide {s.index}: {type(e).__name__}: {e}"

    # Parallel generation; only LLM calls run concurrently. PPTX mutation stays on main thread.
    if client is None or len(kept) <= 1:
        outputs = [_gen_one(s) for s in kept]
    else:
        with ThreadPoolExecutor(max_workers=_workers(), thread_name_prefix="tub-gen") as pool:
            outputs = list(pool.map(_gen_one, kept))

    for idx, _title, script, degraded, err in outputs:
        if err is not None:
            result.errors.append(err)
            continue
        if script is None:
            continue
        append_script(prs, idx, script)
        result.slides_processed += 1
        if degraded:
            result.slides_degraded += 1

    # Visibility: hide unchecked slides; ensure kept slides are visible (idempotent re-runs).
    if hide_indices is not None:
        for s in slides:
            set_slide_visibility(prs, s.index, show=(s.index not in hide_indices))

    if demo_plans:
        add_demo_slides(prs, demo_plans)

    save_deck(prs, deck_out)
    return result
