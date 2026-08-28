"""Typer CLI entry point for the CSA TUB Assistant."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from dotenv import load_dotenv
from rich.console import Console

from .decisions import (
    apply_overrides,
    build_decisions,
    kept_slide_indices,
    load_last_decisions,
    memory_path,
    render_review_table,
    save_decisions,
)
from .errors import AuthError, InventoryError, SharePointError, TOCError
from .generator import ChatClient
from .inventory import CustomerInventory, fetch_inventory
from .logging_utils import configure_logging
from .pipeline import run as run_pipeline
from .style_index import EmbeddingsClient, StyleIndex, build_or_load_index
from .toc import TocEntry, load_toc_xlsx, reconcile, select_slides
from .topics import load_topic_map

app = typer.Typer(add_completion=False, help="CSA TUB Assistant — augment TUB decks with Speaker Notes.")
console = Console()


@app.callback()
def _root() -> None:
    """Force Typer to expose subcommands (e.g. `run`) instead of collapsing to root."""


def _make_client(offline: bool) -> ChatClient | None:
    if offline:
        return None
    from .aoai_client import AzureOpenAIChatClient
    try:
        return AzureOpenAIChatClient()
    except AuthError as e:
        console.print(f"[red]Auth error:[/red] {e}. Falling back to offline mode.")
        return None


def _make_embedder(offline: bool) -> EmbeddingsClient | None:
    if offline:
        return None
    from .aoai_client import AzureOpenAIEmbeddingsClient
    try:
        return AzureOpenAIEmbeddingsClient()
    except AuthError as e:
        console.print(f"[yellow]Embeddings unavailable:[/yellow] {e}. Style retrieval disabled.")
        return None


def _style_dir() -> Path:
    return Path("assets/style")


def _fetch_from_sharepoint(auth_mode: str, work_dir: Path) -> tuple[Path, Path | None]:
    from .auth import get_graph_token
    from .sharepoint import SharePointClient

    site_id = os.getenv("SHAREPOINT_SITE_ID")
    folder = os.getenv("SHAREPOINT_FOLDER_PATH")
    library = os.getenv("SHAREPOINT_LIBRARY") or None
    if not site_id or not folder:
        raise SharePointError("SHAREPOINT_SITE_ID and SHAREPOINT_FOLDER_PATH must be set in .env")

    sp = SharePointClient(site_id, token_provider=lambda: get_graph_token(auth_mode), library=library)  # type: ignore[arg-type]
    deck_meta = sp.latest_deck(folder)
    deck_path = sp.download(deck_meta, work_dir / deck_meta.name)
    toc_meta = sp.matching_toc(folder)
    toc_path = sp.download(toc_meta, work_dir / toc_meta.name) if toc_meta else None
    return deck_path, toc_path


def _load_topic_map(user_override: Path | None) -> dict[str, list[str]]:
    pkg_default = Path(__file__).parent / "data" / "topic_map.yaml"
    user_default = (
        Path(os.getenv("LOCALAPPDATA", str(Path.home())))
        / "TUBAssistant" / "topic_map.user.yaml"
    )
    paths = [pkg_default, user_default]
    if user_override:
        paths.append(user_override)
    return load_topic_map(*paths)


def _fetch_customer_inventory(customer_tenant: str, auth_mode: str) -> CustomerInventory | None:
    from .auth import get_arm_token
    try:
        return fetch_inventory(
            token_provider=lambda: get_arm_token(auth_mode, tenant_id=customer_tenant),  # type: ignore[arg-type]
            customer_tenant_id=customer_tenant,
        )
    except (AuthError, InventoryError) as e:
        console.print(f"[yellow]Inventory unavailable:[/yellow] {e}. Continuing without it.")
        return None


def _customer_context(inv: CustomerInventory | None, max_types: int = 25) -> str:
    if inv is None or not inv.resource_types:
        return ""
    top = sorted(inv.resource_types.items(), key=lambda kv: -kv[1])[:max_types]
    parts = ", ".join(f"{t} ({n})" for t, n in top)
    return f"Customer uses: {parts}. Subscriptions: {inv.subscription_count}."


@app.command()
def run(
    deck: Path | None = typer.Option(None, "--deck", exists=True, dir_okay=False),
    out: Path | None = typer.Option(None, "--out"),
    toc: Path | None = typer.Option(None, "--toc", exists=True, dir_okay=False),
    updates: str | None = typer.Option(None, "--updates", help="Comma-separated Update Titles."),
    customer_tenant: str | None = typer.Option(None, "--customer-tenant"),
    extra_topics: Path | None = typer.Option(None, "--extra-topics", exists=True, dir_okay=False),
    topic_map_file: Path | None = typer.Option(None, "--topic-map", exists=True, dir_okay=False),
    auth: str = typer.Option("interactive", "--auth"),
    offline: bool = typer.Option(False, "--offline"),
    upload: bool = typer.Option(False, "--upload"),
    review: bool = typer.Option(True, "--review/--no-review", help="Show keep/remove review table."),
    overrides: str = typer.Option("", "--overrides", help="e.g. '3,7-9:remove;1:keep'"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    """Run the TUB Assistant pipeline."""
    load_dotenv()
    configure_logging(level=log_level)

    work_dir = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant" / "runs"
    work_dir.mkdir(parents=True, exist_ok=True)

    # Source ----------------------------------------------------------------
    if deck is None:
        try:
            deck, fetched_toc = _fetch_from_sharepoint(auth, work_dir)
            toc = toc or fetched_toc
            console.print(f"[cyan]Fetched:[/cyan] {deck.name}")
        except SharePointError as e:
            console.print(f"[red]SharePoint error:[/red] {e}")
            raise typer.Exit(code=2) from e

    output = out or deck.with_name(deck.stem + " - Speaker Scripts.pptx")

    # TOC -------------------------------------------------------------------
    entries = []
    if toc is not None:
        try:
            entries = load_toc_xlsx(toc)
            if entries and any(not entry.slide_indices for entry in entries):
                from .pptx_io import load_deck, read_slides
                slides = read_slides(load_deck(deck))
                deck_entries = [
                    TocEntry(slide.title, None, (slide.index,), source="deck")
                    for slide in slides if slide.title
                ]
                entries = reconcile(entries, deck_entries)
        except TOCError as e:
            console.print(f"[yellow]TOC parse failed:[/yellow] {e}")

    # Customer inventory ----------------------------------------------------
    inventory: CustomerInventory | None = None
    if customer_tenant:
        console.print(f"[cyan]Connecting to customer tenant[/cyan] (read-only inventory)…")
        inventory = _fetch_customer_inventory(customer_tenant, auth)

    # Decisions -------------------------------------------------------------
    slide_filter: set[int] | None = None
    if entries:
        # Pre-filter by --updates first (TOC scoping).
        wanted_titles = [t.strip() for t in (updates or "").split(",") if t.strip()] or None
        scoped = [e for e in entries if not wanted_titles
                  or e.update_title.lower() in {w.lower() for w in wanted_titles}]

        topic_map = _load_topic_map(topic_map_file)
        mem = memory_path(customer_tenant)
        prior = load_last_decisions(mem)
        decisions = build_decisions(scoped, topic_map, inventory, prior=prior)
        decisions = apply_overrides(decisions, overrides)

        if review:
            render_review_table(decisions, console)

        slide_filter = kept_slide_indices(decisions) or None
        save_decisions(mem, decisions)

        kept = sum(1 for d in decisions if d.keep)
        console.print(
            f"[cyan]Decisions:[/cyan] {kept}/{len(decisions)} updates kept, "
            f"{0 if slide_filter is None else len(slide_filter)} slides selected"
        )
    elif updates:
        # No TOC, but user passed update titles: best-effort title -> slides selection skipped.
        console.print("[yellow]--updates ignored: TOC not available.[/yellow]")
        _ = select_slides  # keep import used in tests of toc

    # Generation ------------------------------------------------------------
    client = _make_client(offline=offline)
    customer_ctx = _customer_context(inventory)

    style_index: StyleIndex | None = None
    embedder: EmbeddingsClient | None = None
    if client is not None:
        embedder = _make_embedder(offline=False)
        if embedder is not None:
            try:
                style_index = build_or_load_index(_style_dir(), embedder)
            except Exception as e:
                console.print(f"[yellow]Style index unavailable:[/yellow] {type(e).__name__}: {e}")

    # Azure Updates index (ground truth) - skip in offline mode to keep tests hermetic.
    updates_index = None
    update_title_by_slide: dict[int, str] | None = None
    if client is not None and entries:
        from .azure_updates import UpdatesIndex, fetch_azure_updates
        try:
            items = fetch_azure_updates()
            if items:
                updates_index = UpdatesIndex.build(items)
                console.print(f"[cyan]Azure Updates:[/cyan] {len(items)} entries indexed")
        except Exception as e:  # noqa: BLE001
            console.print(f"[yellow]Azure Updates unavailable:[/yellow] {type(e).__name__}: {e}")
        if updates_index is not None:
            update_title_by_slide = {
                i: e.update_title for e in entries for i in e.slide_indices
            }

    result = run_pipeline(
        deck, output, client=client, slide_filter=slide_filter, customer_context=customer_ctx,
        style_index=style_index, embedder=embedder,
        update_title_by_slide=update_title_by_slide, updates_index=updates_index,
    )

    mode = "offline" if client is None else "aoai"
    console.print(
        f"[green]Done ({mode}).[/green] processed={result.slides_processed} "
        f"degraded={result.slides_degraded} skipped={result.slides_skipped} "
        f"total={result.slides_total} -> {output}"
    )
    if result.errors:
        console.print("[yellow]Errors:[/yellow]")
        for e in result.errors:
            console.print(f"  - {e}")

    # Upload ----------------------------------------------------------------
    if upload:
        try:
            from .auth import get_graph_token
            from .sharepoint import SharePointClient
            site_id = os.getenv("SHAREPOINT_SITE_ID", "")
            folder = (os.getenv("SHAREPOINT_FOLDER_PATH", "") + "/Generated").strip("/")
            library = os.getenv("SHAREPOINT_LIBRARY") or None
            sp = SharePointClient(site_id, token_provider=lambda: get_graph_token(auth), library=library)  # type: ignore[arg-type]
            url = sp.upload(folder, output)
            console.print(f"[green]Uploaded:[/green] {url}")
        except SharePointError as e:
            console.print(f"[red]Upload failed:[/red] {e}")


@app.command()
def index(
    style_dir: Path = typer.Option(Path("assets/style"), "--style-dir", exists=True, file_okay=False),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    """Build or refresh the local style index from prior TUB decks."""
    load_dotenv()
    configure_logging(level=log_level)
    embedder = _make_embedder(offline=False)
    if embedder is None:
        console.print("[red]Cannot index without embeddings client.[/red]")
        raise typer.Exit(code=2)
    idx = build_or_load_index(style_dir, embedder)
    if idx is None:
        console.print("[red]Index build failed.[/red]")
        raise typer.Exit(code=2)
    console.print("[green]Style index ready.[/green]")


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(8765, "--port"),
    reload: bool = typer.Option(False, "--reload"),
    log_level: str = typer.Option("INFO", "--log-level"),
) -> None:
    """Run the local web app (FastAPI + bundled SPA)."""
    load_dotenv()
    configure_logging(level=log_level)
    try:
        import uvicorn
    except ImportError as e:
        console.print(f"[red]uvicorn not installed:[/red] {e}")
        raise typer.Exit(code=2) from e
    console.print(f"[green]TUB Assistant web UI[/green] -> http://{host}:{port}")
    uvicorn.run("webapp.main:app", host=host, port=port, reload=reload, log_level=log_level.lower())


@app.command("clear-auth-cache")
def clear_auth_cache() -> None:
    """Delete the local MSAL token cache (forces a fresh sign-in next time).

    Useful when you hit AADSTS90013 or another stale-account error -- a leftover
    account from a previous tenant gets carried into the next sign-in attempt.
    """
    import os
    from pathlib import Path
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant"
    cache = base / "msal_cache.bin"
    if cache.exists():
        cache.unlink()
        console.print(f"[green]Deleted[/green] {cache}")
    else:
        console.print(f"[yellow]No cache file at[/yellow] {cache}")


if __name__ == "__main__":
    app()
