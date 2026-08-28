"""SQLite-backed style index over prior TUB decks.

Indexes speaker-notes text from PPTX files into a local cache and returns top-k
similar exemplars by cosine similarity. Uses Azure OpenAI embeddings via a
small protocol so unit tests can swap in a deterministic fake.
"""

from __future__ import annotations

import hashlib
import logging
import math
import sqlite3
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol

from pptx import Presentation

from .pptx_io import SCRIPT_BEGIN

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deck TEXT NOT NULL,
    slide_idx INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    notes TEXT NOT NULL,
    vec BLOB NOT NULL,
    UNIQUE(deck, slide_idx)
);
CREATE TABLE IF NOT EXISTS meta (
    deck TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    sha TEXT NOT NULL
);
"""

EMBED_BATCH = 256


class EmbeddingsClient(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class StyleExemplar:
    deck: str
    slide_title: str
    speaker_script: str
    similarity: float = 0.0


# ---------- vector helpers (pure stdlib) ----------

def _pack(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def _unpack(blob: bytes) -> list[float]:
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


# ---------- PPTX extraction ----------

def _extract(deck_path: Path) -> list[tuple[int, str, str, str]]:
    """Return [(slide_idx, title, body, notes)] for slides that have non-empty notes.

    Strips any prior `--- Speaker Script ---` block so we only key on the human-authored notes.
    """
    out: list[tuple[int, str, str, str]] = []
    prs = Presentation(str(deck_path))
    for idx, slide in enumerate(prs.slides):
        title = ""
        body_parts: list[str] = []
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            text = shape.text_frame.text.strip()
            if not text:
                continue
            if shape == slide.shapes.title:
                title = text
            else:
                body_parts.append(text)
        body = "\n".join(body_parts)
        notes = ""
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text or ""
            if SCRIPT_BEGIN in notes:
                notes = notes.split(SCRIPT_BEGIN, 1)[0].rstrip()
        if not notes.strip():
            continue
        out.append((idx, title, body, notes.strip()))
    return out


def _file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(64 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------- StyleIndex ----------

class StyleIndex:
    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(cache_path))
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # context-manager sugar
    def __enter__(self) -> "StyleIndex":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def needs_rebuild(self, deck_path: Path) -> bool:
        row = self._conn.execute(
            "SELECT mtime, sha FROM meta WHERE deck = ?", (str(deck_path),)
        ).fetchone()
        if row is None:
            return True
        mtime = deck_path.stat().st_mtime
        if abs(row[0] - mtime) < 1e-3:
            return False
        return row[1] != _file_sha(deck_path)

    def index_deck(self, deck_path: Path, embedder: EmbeddingsClient) -> int:
        """Index one PPTX file. Returns number of slides indexed (0 if no notes/unchanged)."""
        if not self.needs_rebuild(deck_path):
            return 0
        rows = _extract(deck_path)
        if not rows:
            self._record_meta(deck_path)
            return 0
        # build embedding inputs: title + a slice of body + notes
        texts = [f"{title}\n{body[:600]}\n{notes[:800]}" for _idx, title, body, notes in rows]
        vectors: list[list[float]] = []
        for i in range(0, len(texts), EMBED_BATCH):
            vectors.extend(embedder.embed(texts[i : i + EMBED_BATCH]))
        if len(vectors) != len(rows):
            raise RuntimeError("embedder returned wrong number of vectors")
        # replace rows for this deck atomically
        with self._conn:
            self._conn.execute("DELETE FROM entries WHERE deck = ?", (str(deck_path),))
            self._conn.executemany(
                "INSERT INTO entries(deck, slide_idx, title, body, notes, vec) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (str(deck_path), idx, title, body, notes, _pack(vec))
                    for (idx, title, body, notes), vec in zip(rows, vectors)
                ],
            )
            self._record_meta(deck_path)
        log.info("indexed deck slides=%d", len(rows))
        return len(rows)

    def _record_meta(self, deck_path: Path) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(deck, mtime, sha) VALUES (?, ?, ?)",
            (str(deck_path), deck_path.stat().st_mtime, _file_sha(deck_path)),
        )

    def index_dir(self, style_dir: Path, embedder: EmbeddingsClient) -> int:
        total = 0
        for deck in sorted(style_dir.glob("*.pptx")):
            total += self.index_deck(deck, embedder)
        return total

    def top_k(
        self, query_text: str, embedder: EmbeddingsClient, k: int = 3
    ) -> list[StyleExemplar]:
        qvec = embedder.embed([query_text])[0]
        return self.top_k_for_vector(qvec, k=k)

    def top_k_for_vector(
        self, qvec: list[float], k: int = 3
    ) -> list[StyleExemplar]:
        """Score against an already-embedded query vector. Avoids per-slide embed calls."""
        rows = self._conn.execute(
            "SELECT deck, title, notes, vec FROM entries"
        ).fetchall()
        if not rows:
            return []
        scored: list[tuple[float, str, str, str]] = []
        for deck, title, notes, blob in rows:
            sim = _cosine(qvec, _unpack(blob))
            scored.append((sim, deck, title, notes))
        scored.sort(key=lambda t: -t[0])
        return [
            StyleExemplar(deck=Path(d).name, slide_title=t, speaker_script=n, similarity=s)
            for s, d, t, n in scored[:k]
        ]


# ---------- module-level convenience ----------

def default_cache_path() -> Path:
    import os
    base = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "TUBAssistant"
    return base / "style_index.sqlite"


def build_or_load_index(
    style_dir: Path,
    embedder: EmbeddingsClient | None,
    cache_path: Path | None = None,
) -> StyleIndex | None:
    """Open the cache and (re)index any changed decks. Returns None if no embedder.

    Safe to call repeatedly: only changed/new decks are re-embedded.
    """
    cache = cache_path or default_cache_path()
    idx = StyleIndex(cache)
    if embedder is None:
        return idx  # read-only mode
    if style_dir.exists():
        idx.index_dir(style_dir, embedder)
    return idx


# ---------- verbatim guard ----------

def find_verbatim_overlap(generated: str, exemplars: Iterable[StyleExemplar], window: int = 9) -> str | None:
    """Return the first >=`window`-word verbatim span found in any exemplar, or None.

    `window` defaults to 9 because the spec forbids copying more than 8 consecutive words.
    """
    gen_words = generated.lower().split()
    if len(gen_words) < window:
        return None
    gen_grams = {" ".join(gen_words[i : i + window]) for i in range(len(gen_words) - window + 1)}
    for ex in exemplars:
        ex_words = ex.speaker_script.lower().split()
        for j in range(len(ex_words) - window + 1):
            gram = " ".join(ex_words[j : j + window])
            if gram in gen_grams:
                return gram
    return None
