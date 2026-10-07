"""In-process job manager: runs the pipeline in a background thread, streams events via SSE.

Single-user local app: no Redis, no Celery — just a dict + a thread per job.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.azure_updates import UpdatesIndex, fetch_azure_updates
from app.demo import DemoPlan
from app.errors import TUBAssistantError
from app.generator import SlideContext, fallback, generate_with_fallback
from app.pipeline import RunResult, _azure_update_context, _compose_customer_context
from app.pptx_io import (
    add_demo_slides,
    append_script,
    load_deck,
    read_slides,
    save_deck,
    set_slide_visibility,
)

from . import history
from .paths import LOCAL_OWNER

log = logging.getLogger(__name__)


@dataclass
class JobEvent:
    seq: int
    type: str  # "log" | "progress" | "slide" | "done" | "error"
    data: dict[str, Any]


@dataclass
class Job:
    id: str
    owner: str = LOCAL_OWNER
    status: str = "pending"  # pending | running | done | error
    events: list[JobEvent] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition)
    result: dict[str, Any] | None = None

    def add(self, event_type: str, **data: Any) -> None:
        with self.cond:
            self.events.append(JobEvent(seq=len(self.events), type=event_type, data=data))
            self.cond.notify_all()

    def wait_for(self, after_seq: int, timeout: float = 30.0) -> list[JobEvent]:
        with self.cond:
            if len(self.events) <= after_seq:
                self.cond.wait(timeout=timeout)
            return list(self.events[after_seq:])


_JOBS: dict[str, Job] = {}
_LOCK = threading.Lock()


def get_job(job_id: str, owner: str) -> Job | None:
    """Return the in-flight job only when it belongs to ``owner``."""
    job = _JOBS.get(job_id)
    return job if job is not None and job.owner == owner else None


def submit_run(
    *,
    owner: str,
    deck_in: Path,
    deck_out: Path,
    slide_filter: set[int] | None,
    customer_context: str,
    customer_tenant_hash: str | None,
    use_aoai: bool,
    update_title_by_slide: dict[int, str] | None = None,
    relevance_by_slide: dict[int, str] | None = None,
    hide_indices: set[int] | None = None,
    demo_plans: list[DemoPlan] | None = None,
    consumption_by_slide: dict[int, str] | None = None,
) -> str:
    job = Job(id=uuid.uuid4().hex, owner=owner)
    with _LOCK:
        _JOBS[job.id] = job

    def _worker() -> None:
        job.status = "running"
        rec = history.RunRecord(
            id=job.id,
            started_at=time.time(),
            finished_at=None,
            deck_name=deck_in.name,
            deck_path=str(deck_in),
            output_path=None,
            customer_tenant_hash=customer_tenant_hash,
            slides_total=0,
            slides_processed=0,
            slides_degraded=0,
            slides_skipped=0,
            status="running",
            errors=[],
            owner=owner,
        )
        history.insert(rec)
        job.add("log", message=f"Loading deck: {deck_in.name}")
        try:
            client = None
            embedder = None
            style_index = None
            if use_aoai:
                from app.aoai_client import AzureOpenAIChatClient, AzureOpenAIEmbeddingsClient
                from app.errors import AuthError
                from app.style_index import build_or_load_index

                from .paths import style_cache, style_dir
                try:
                    client = AzureOpenAIChatClient()
                except AuthError as e:
                    job.add("log", message=f"AOAI unavailable: {e}; falling back to offline mode")
                if client is not None:
                    try:
                        embedder = AzureOpenAIEmbeddingsClient()
                        style_index = build_or_load_index(style_dir(), embedder, cache_path=style_cache())
                    except Exception as e:  # noqa: BLE001
                        job.add("log", message=f"Style index disabled: {type(e).__name__}: {e}")
                        embedder = None
                        style_index = None

            prs = load_deck(deck_in)
            slides = read_slides(prs)
            result = RunResult(deck_in=deck_in, deck_out=deck_out, slides_total=len(slides))
            job.add("progress", total=len(slides), processed=0)

            kept = [s for s in slides if slide_filter is None or s.index in slide_filter]
            result.slides_skipped = len(slides) - len(kept)

            # Build the Azure Updates index once per run; cached on disk for 24h.
            updates_index: UpdatesIndex | None = None
            if use_aoai and kept:
                try:
                    items = fetch_azure_updates()
                    if items:
                        updates_index = UpdatesIndex.build(items)
                        job.add("log",
                                message=f"Azure Updates index loaded ({len(items)} entries)")
                    else:
                        job.add("log", message="Azure Updates index empty; skipping grounding")
                except Exception as e:  # noqa: BLE001
                    job.add("log", message=f"Azure Updates fetch failed: {type(e).__name__}: {e}")

            # Pre-embed all per-slide style queries in a few batched calls
            # (one round-trip per ~64 slides instead of one per slide).
            from app.pipeline import _batch_embed_queries, _workers as _gen_workers

            # Diagnostic: how many kept slides actually got grounding signals.
            with_relevance = sum(
                1 for s in kept if (relevance_by_slide or {}).get(s.index)
            )
            with_update_title = sum(
                1 for s in kept if (update_title_by_slide or {}).get(s.index)
            )
            with_consumption = sum(
                1 for s in kept if (consumption_by_slide or {}).get(s.index)
            )
            job.add("log",
                    message=f"Grounding: {with_update_title}/{len(kept)} slides have an "
                            f"update title, {with_relevance}/{len(kept)} have matched "
                            f"customer resources, {with_consumption}/{len(kept)} have an "
                            f"ACR consumption trend")

            exemplars_by_idx: dict[int, list] = {}
            if client is not None and style_index is not None and embedder is not None and kept:
                queries = [f"{s.title}\n{s.body[:600]}" for s in kept]
                try:
                    qvecs = _batch_embed_queries(embedder, queries)
                    for s, qv in zip(kept, qvecs):
                        try:
                            exemplars_by_idx[s.index] = style_index.top_k_for_vector(qv)
                        except Exception:  # noqa: BLE001
                            exemplars_by_idx[s.index] = []
                except Exception as e:  # noqa: BLE001
                    job.add("log", message=f"Batched query embedding failed: {type(e).__name__}: {e}")

            # Generate concurrently. Only the LLM call runs in the worker threads;
            # PPTX mutation and event emission are serialized on the main worker thread.
            from concurrent.futures import ThreadPoolExecutor, as_completed

            def _gen_one(s):
                per_slide_ctx = _compose_customer_context(
                    customer_context,
                    (relevance_by_slide or {}).get(s.index, ""),
                )
                upd_title = (update_title_by_slide or {}).get(s.index, "") or ""
                ctx = SlideContext(
                    title=s.title, body=s.body,
                    existing_notes=s.existing_notes, customer_context=per_slide_ctx,
                    update_title=upd_title,
                    consumption_trend=(consumption_by_slide or {}).get(s.index, ""),
                    azure_update_context=_azure_update_context(
                        s.index, s.title, update_title_by_slide, updates_index
                    ),
                )
                try:
                    if client is None:
                        return s, fallback(ctx), True, None
                    exemplars = exemplars_by_idx.get(s.index, [])
                    script, degraded = generate_with_fallback(client, ctx, exemplars)
                    return s, script, degraded, None
                except TUBAssistantError as e:
                    return s, None, False, f"slide {s.index}: {type(e).__name__}: {e}"

            workers = _gen_workers() if client is not None else 1
            pool: ThreadPoolExecutor | None = None
            if workers <= 1 or len(kept) <= 1:
                completed = (_gen_one(s) for s in kept)
            else:
                pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tub-gen")
                futures = [pool.submit(_gen_one, s) for s in kept]
                completed = (f.result() for f in as_completed(futures))

            try:
                for s, script, degraded, err in completed:
                    if err is not None:
                        result.errors.append(err)
                        job.add("log", message=err)
                        continue
                    if script is None:
                        continue
                    append_script(prs, s.index, script)
                    result.slides_processed += 1
                    if degraded:
                        result.slides_degraded += 1
                    job.add(
                        "slide",
                        index=s.index, title=s.title, degraded=degraded,
                        script=script.render(),
                    )
                    job.add("progress",
                            total=len(slides),
                            processed=result.slides_processed + result.slides_skipped,
                            degraded=result.slides_degraded)
            finally:
                if pool is not None:
                    pool.shutdown(wait=True)

            # Visibility: hide unchecked slides; ensure kept stays visible (idempotent).
            if hide_indices is not None:
                hidden = 0
                for s in slides:
                    show = s.index not in hide_indices
                    set_slide_visibility(prs, s.index, show=show)
                    if not show:
                        hidden += 1
                if hidden:
                    job.add("log", message=f"Hid {hidden} unchecked slide(s) in output deck")

            if demo_plans:
                created = add_demo_slides(prs, demo_plans)
                visible = sum(1 for _, kind in created if kind == "visible")
                setup = sum(1 for _, kind in created if kind == "setup")
                job.add(
                    "log",
                    message=f"Added {visible} customer demo slide(s) and "
                    f"{setup} presenter setup slide(s)",
                )

            save_deck(prs, deck_out)
            job.result = {
                "output_path": str(deck_out),
                "slides_total": result.slides_total,
                "slides_processed": result.slides_processed,
                "slides_degraded": result.slides_degraded,
                "slides_skipped": result.slides_skipped,
                "errors": result.errors,
            }
            job.status = "done"
            history.update(
                job.id, status="done", output_path=str(deck_out),
                slides_total=result.slides_total,
                slides_processed=result.slides_processed,
                slides_degraded=result.slides_degraded,
                slides_skipped=result.slides_skipped,
                errors=result.errors,
            )
            job.add("done", **job.result)
        except Exception as e:  # noqa: BLE001
            log.exception("job %s failed", job.id)
            job.status = "error"
            err = f"{type(e).__name__}: {e}"
            history.update(job.id, status="error", errors=[err])
            job.add("error", message=err, traceback=traceback.format_exc(limit=4))

    threading.Thread(target=_worker, name=f"job-{job.id[:8]}", daemon=True).start()
    return job.id


async def stream_events(job_id: str, owner: str):
    """Async generator for SSE: yields events as soon as they're produced."""
    job = get_job(job_id, owner)
    if job is None:
        yield {"event": "error", "data": '{"message":"unknown job"}'}
        return
    cursor = 0
    while True:
        # offload the blocking wait so we don't peg the event loop
        events = await asyncio.to_thread(job.wait_for, cursor, 15.0)
        for ev in events:
            yield {"event": ev.type, "data": _json(ev.data)}
            cursor = ev.seq + 1
        if job.status in ("done", "error") and cursor >= len(job.events):
            return


def _json(d: dict[str, Any]) -> str:
    import json
    return json.dumps(d)
