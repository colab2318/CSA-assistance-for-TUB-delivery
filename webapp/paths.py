"""Workspace paths used by the web app."""

from __future__ import annotations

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
