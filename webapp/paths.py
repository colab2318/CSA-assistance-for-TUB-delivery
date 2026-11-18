"""Workspace paths used by the web app."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def base_dir() -> Path:
    # Allow explicit override (e.g. for containers / App Service).
    override = os.getenv("TUB_DATA_DIR")
    if override:
        base = Path(override)
    elif os.getenv("WEBSITE_INSTANCE_ID"):
        # Running on Azure App Service. /home is the only persistent path.
        base = Path("/home/data/TUBAssistant")
    else:
        base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant"
    base.mkdir(parents=True, exist_ok=True)
    return base


def runs_dir() -> Path:
    p = base_dir() / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def uploads_dir() -> Path:
    p = base_dir() / "uploads"
    p.mkdir(parents=True, exist_ok=True)
    return p


LOCAL_OWNER = "local"


def owner_key(owner: str) -> str | None:
    """Stable, non-reversible folder key for a signed-in user; None for the local user."""
    if not owner or owner == LOCAL_OWNER:
        return None
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()[:24]


def _owner_dir(root: Path, owner: str) -> Path:
    key = owner_key(owner)
    p = root if key is None else root / "users" / key
    p.mkdir(parents=True, exist_ok=True)
    return p


def user_uploads_dir(owner: str) -> Path:
    """Uploaded decks/TOCs visible only to ``owner`` (the local user keeps the root folder)."""
    return _owner_dir(uploads_dir(), owner)


def user_runs_dir(owner: str) -> Path:
    """Generated decks visible only to ``owner`` (the local user keeps the root folder)."""
    return _owner_dir(runs_dir(), owner)


def history_db() -> Path:
    return base_dir() / "history.sqlite"


def style_dir() -> Path:
    override = os.getenv("TUB_STYLE_DIR")
    if override:
        p = Path(override)
    elif os.getenv("WEBSITE_INSTANCE_ID"):
        p = Path("/home/data/TUBAssistant/style")
    else:
        p = Path("assets/style")
    p.mkdir(parents=True, exist_ok=True)
    return p


def style_cache() -> Path:
    return base_dir() / "style_index.sqlite"


def demo_examples_dir() -> Path:
    """Folder of example demo transcripts/decks used to learn demo structure and style."""
    override = os.getenv("TUB_DEMO_EXAMPLES_DIR")
    if override:
        p = Path(override)
    elif os.getenv("WEBSITE_INSTANCE_ID"):
        p = Path("/home/data/TUBAssistant/demo_examples")
    else:
        p = Path("assets/demo_examples")
    p.mkdir(parents=True, exist_ok=True)
    return p


def demo_examples_cache() -> Path:
    return base_dir() / "demo_examples.json"


def demo_recommendations_cache() -> Path:
    """Public-documentation-only cache of demo recommendations (no customer data)."""
    return base_dir() / "demo_recommendations.json"
