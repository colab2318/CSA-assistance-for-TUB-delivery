"""Learn demo structure and presenter style from prior human-authored examples.

Examples come from two topic-agnostic sources:

* slides that use a *Demo* layout in prior TUB decks (for example a demo topic slide followed
  by a demo content slide with its presenter hints); and
* transcripts exported from recorded demo videos (``.vtt``, ``.srt``, ``.txt``, ``.md``,
  ``.docx``).

Nothing here knows about a specific Azure service. Examples are ranked against the selected
update only by lexical similarity and are supplied to the model as style references, never as
facts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.etree import ElementTree

from pptx import Presentation

from .pptx_io import DEMO_SCRIPT_BEGIN, SCRIPT_BEGIN, SETUP_SCRIPT_BEGIN

log = logging.getLogger(__name__)

TRANSCRIPT_EXTENSIONS = (".vtt", ".srt", ".txt", ".md", ".docx")
DECK_EXTENSIONS = (".pptx",)
MAX_EXAMPLE_CHARS = 2500
MAX_TOTAL_CHARS = 8000
MAX_TRANSCRIPT_CHARS = 60000
_CACHE_VERSION = 1

_WORD_RE = re.compile(r"[a-z0-9]+")
_DEMO_LAYOUT_RE = re.compile(r"\bdemo\b", re.IGNORECASE)
_GENERATED_TITLE_RE = re.compile(r"presenter only", re.IGNORECASE)
_STOP_WORDS = {
    "and",
    "announcing",
    "are",
    "available",
    "azure",
    "can",
    "demo",
    "for",
    "from",
    "generally",
    "how",
    "into",
    "microsoft",
    "new",
    "now",
    "preview",
    "public",
    "show",
    "that",
    "the",
    "this",
    "use",
    "using",
    "what",
    "will",
    "with",
    "you",
    "your",
}
_PROCEDURE_RE = re.compile(
    r"\b(?:add|browse|choose|click|configure|copy|create|deploy|enable|enter|go to|navigate|"
    r"open|paste|register|run|save|search|select|set|sign in|submit|type|upload)\b",
    re.IGNORECASE,
)
_VTT_TIMING_RE = re.compile(
    r"^\s*(?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3}\s*-->\s*(?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3}"
)
_VTT_TAG_RE = re.compile(r"<v\s+([^>]+)>|</v>|<[^>]+>")
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class DemoExample:
    source: str
    title: str
    content: str
    presenter_notes: str
    kind: str  # "deck" or "transcript"

    def words(self) -> set[str]:
        return _meaningful_words(f"{self.title}\n{self.content}\n{self.presenter_notes}")


def _meaningful_words(text: str) -> set[str]:
    return {
        word
        for word in _WORD_RE.findall(text.casefold())
        if len(word) >= 3 and word not in _STOP_WORDS
    }


def _clean_lines(text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _strip_generated_notes(notes: str) -> str:
    for marker in (SCRIPT_BEGIN, DEMO_SCRIPT_BEGIN, SETUP_SCRIPT_BEGIN):
        if marker in notes:
            notes = notes.split(marker, 1)[0]
    notes = _clean_lines(notes)
    return notes if len(_WORD_RE.findall(notes)) >= 3 else ""


def _normalized_title(title: str) -> str:
    return " ".join(_WORD_RE.findall(title.casefold()))


# ---------- deck extraction ----------

def extract_deck_examples(deck_path: Path) -> list[DemoExample]:
    """Return demo examples authored with a Demo slide layout in a prior deck."""
    prs = Presentation(str(deck_path))
    groups: list[dict[str, object]] = []
    for index, slide in enumerate(prs.slides, 1):
        if not _DEMO_LAYOUT_RE.search(slide.slide_layout.name or ""):
            continue
        title_shape = slide.shapes.title
        title = (
            title_shape.text_frame.text.strip()
            if title_shape is not None and title_shape.has_text_frame
            else ""
        )
        if _GENERATED_TITLE_RE.search(title):
            continue
        raw_notes = (
            (slide.notes_slide.notes_text_frame.text or "") if slide.has_notes_slide else ""
        )
        if DEMO_SCRIPT_BEGIN in raw_notes or SETUP_SCRIPT_BEGIN in raw_notes:
            continue
        body = _clean_lines(
            "\n".join(
                shape.text_frame.text
                for shape in slide.shapes
                if shape.has_text_frame
                and shape != title_shape
                and shape.text_frame.text.strip()
            )
        )
        notes = _strip_generated_notes(raw_notes)
        key = _normalized_title(title)
        previous = groups[-1] if groups else None
        if (
            previous is not None
            and key
            and previous["key"] == key
            and previous["last_index"] == index - 1
        ):
            previous["body"] = _clean_lines(f"{previous['body']}\n{body}")
            previous["notes"] = _clean_lines(f"{previous['notes']}\n{notes}")
            previous["last_index"] = index
            continue
        groups.append(
            {
                "key": key,
                "title": title,
                "body": body,
                "notes": notes,
                "first_index": index,
                "last_index": index,
            }
        )
    examples: list[DemoExample] = []
    for group in groups:
        content = str(group["body"])
        notes = str(group["notes"])
        if len(_WORD_RE.findall(f"{content} {notes}")) < 12:
            continue
        first, last = group["first_index"], group["last_index"]
        slides = f"slide {first}" if first == last else f"slides {first}-{last}"
        examples.append(
            DemoExample(
                source=f"{deck_path.name}, {slides}",
                title=str(group["title"]) or deck_path.stem,
                content=content,
                presenter_notes=notes,
                kind="deck",
            )
        )
    return examples


# ---------- transcript extraction ----------

def _caption_text(text: str) -> str:
    lines: list[str] = []
    last_speaker = ""
    for raw in text.splitlines():
        line = raw.strip()
        if (
            not line
            or line.upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION"))
            or line.isdigit()
            or _VTT_TIMING_RE.match(line)
        ):
            continue
        speaker_match = re.match(r"<v\s+([^>]+)>", line)
        speaker = speaker_match.group(1).strip() if speaker_match else ""
        spoken = _VTT_TAG_RE.sub("", line).strip()
        if not spoken:
            continue
        if speaker and speaker != last_speaker:
            spoken = f"{speaker}: {spoken}"
            last_speaker = speaker
        if lines and lines[-1] == spoken:
            continue
        lines.append(spoken)
    return "\n".join(lines)


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    paragraphs = [
        "".join(node.text or "" for node in paragraph.iter(f"{_W_NS}t"))
        for paragraph in root.iter(f"{_W_NS}p")
    ]
    return "\n".join(paragraph for paragraph in paragraphs if paragraph.strip())


def read_transcript(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix == ".docx":
        text = _docx_text(path)
    else:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    if suffix in (".vtt", ".srt") or text.lstrip().upper().startswith("WEBVTT"):
        text = _caption_text(text)
    return _clean_lines(text)[:MAX_TRANSCRIPT_CHARS]


def _most_procedural_excerpt(text: str, limit: int) -> str:
    """Keep the transcript windows that show the most hands-on demo actions."""
    if len(text) <= limit:
        return text
    chunk_size = max(400, limit // 3)
    lines = text.splitlines()
    chunks: list[str] = []
    current: list[str] = []
    for line in lines:
        current.append(line)
        if sum(len(item) + 1 for item in current) >= chunk_size:
            chunks.append("\n".join(current))
            current = []
    if current:
        chunks.append("\n".join(current))
    ranked = sorted(
        range(len(chunks)),
        key=lambda i: (-len(_PROCEDURE_RE.findall(chunks[i])), i),
    )
    chosen: list[int] = []
    used = 0
    for i in ranked:
        if used + len(chunks[i]) > limit:
            continue
        chosen.append(i)
        used += len(chunks[i]) + 5
    return "\n...\n".join(chunks[i] for i in sorted(chosen)) or text[:limit]


def extract_transcript_example(path: Path) -> DemoExample | None:
    text = read_transcript(path)
    if len(_WORD_RE.findall(text)) < 12:
        return None
    title = re.sub(r"[_]+", " ", path.stem).strip()
    return DemoExample(
        source=path.name,
        title=title,
        content=text,
        presenter_notes="",
        kind="transcript",
    )


# ---------- loading with cache ----------

def _fingerprint(path: Path) -> str:
    stat = path.stat()
    return hashlib.sha256(
        f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode()
    ).hexdigest()


def _example_files(roots: Iterable[Path]) -> list[Path]:
    files: dict[Path, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.iterdir():
            if path.name.startswith(("~$", ".")) or not path.is_file():
                continue
            if path.suffix.casefold() in DECK_EXTENSIONS + TRANSCRIPT_EXTENSIONS:
                if path.name.casefold() == "readme.md":
                    continue
                files.setdefault(path.resolve(), path)
    return sorted(files.values(), key=lambda p: (-p.stat().st_mtime, p.name))


def _read_cache(cache_path: Path | None) -> dict[str, list[dict[str, str]]]:
    if cache_path is None or not cache_path.exists():
        return {}
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("version") != _CACHE_VERSION:
        return {}
    files = payload.get("files")
    return files if isinstance(files, dict) else {}


def _write_cache(cache_path: Path | None, files: dict[str, list[dict[str, str]]]) -> None:
    if cache_path is None:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"version": _CACHE_VERSION, "files": files}),
            encoding="utf-8",
        )
    except OSError as exc:
        log.warning("demo example cache not written: %s", type(exc).__name__)


def load_demo_examples(
    roots: Sequence[Path],
    *,
    cache_path: Path | None = None,
) -> list[DemoExample]:
    """Load demo examples from prior decks and demo transcripts under ``roots``.

    Newer files win when the same demo title appears in several decks.
    """
    cache = _read_cache(cache_path)
    fresh: dict[str, list[dict[str, str]]] = {}
    examples: list[DemoExample] = []
    seen_titles: set[tuple[str, str]] = set()
    for path in _example_files(roots):
        key = _fingerprint(path)
        cached = cache.get(key)
        if cached is None:
            try:
                if path.suffix.casefold() in DECK_EXTENSIONS:
                    found = extract_deck_examples(path)
                else:
                    transcript = extract_transcript_example(path)
                    found = [transcript] if transcript is not None else []
            except Exception as exc:  # one bad example must not block demos
                log.warning(
                    "demo example skipped for %s: %s",
                    path.name,
                    type(exc).__name__,
                )
                found = []
            cached = [asdict(example) for example in found]
        fresh[key] = cached
        for item in cached:
            example = DemoExample(**item)
            title_key = (example.kind, _normalized_title(example.title))
            if example.kind == "deck" and title_key in seen_titles:
                continue
            seen_titles.add(title_key)
            examples.append(example)
    if fresh != cache:
        _write_cache(cache_path, fresh)
    return examples


# ---------- selection and prompt formatting ----------

def _similarity(example: DemoExample, query_words: set[str], title_words: set[str]) -> float:
    words = example.words()
    if not words:
        return 0.0
    example_title_words = _meaningful_words(example.title)
    overlap = len(query_words & words) / max(1, min(len(query_words), 40))
    title_overlap = len(title_words & example_title_words) / max(1, len(title_words))
    return 3.0 * title_overlap + overlap


def _richness(example: DemoExample) -> float:
    text = f"{example.content}\n{example.presenter_notes}"
    return min(len(_PROCEDURE_RE.findall(text)), 20) / 20


def select_demo_examples(
    examples: Sequence[DemoExample],
    *,
    update_title: str,
    source_text: str = "",
    limit: int = 3,
) -> list[DemoExample]:
    """Pick the most similar examples while keeping both example kinds represented."""
    if not examples or limit <= 0:
        return []
    title_words = _meaningful_words(update_title)
    query_words = title_words | _meaningful_words(source_text[:4000])
    ranked = sorted(
        examples,
        key=lambda example: (
            -(_similarity(example, query_words, title_words) + 0.25 * _richness(example)),
            example.source,
        ),
    )
    selected: list[DemoExample] = []
    for kind in ("transcript", "deck"):
        best = next((example for example in ranked if example.kind == kind), None)
        if best is not None and len(selected) < limit:
            selected.append(best)
    for example in ranked:
        if len(selected) >= limit:
            break
        if example not in selected:
            selected.append(example)
    return sorted(selected, key=ranked.index)


def format_demo_example(example: DemoExample, *, max_chars: int = MAX_EXAMPLE_CHARS) -> str:
    origin = (
        "transcript of a recorded demo video"
        if example.kind == "transcript"
        else "prior human-authored TUB demo slide"
    )
    header = f"SOURCE: {example.source} ({origin})\nTITLE: {example.title}\n"
    if example.kind == "transcript":
        label = "TRANSCRIPT EXCERPT:\n"
        budget = max(200, max_chars - len(header) - len(label))
        excerpt = _most_procedural_excerpt(example.content, budget)
        return (header + label + excerpt)[:max_chars]
    content_label = "SLIDE CONTENT:\n"
    notes_label = "\nPRESENTER NOTES:\n"
    budget = max(200, max_chars - len(header) - len(content_label) - len(notes_label))
    notes_budget = min(len(example.presenter_notes), budget // 2)
    text = header + content_label + example.content[: budget - notes_budget]
    if example.presenter_notes:
        text += notes_label + example.presenter_notes[:notes_budget]
    return text[:max_chars]


def format_demo_examples(
    examples: Sequence[DemoExample],
    *,
    max_total_chars: int = MAX_TOTAL_CHARS,
) -> list[str]:
    formatted: list[str] = []
    used = 0
    for example in examples:
        remaining = max_total_chars - used
        if remaining < 300:
            break
        text = format_demo_example(example, max_chars=min(MAX_EXAMPLE_CHARS, remaining))
        formatted.append(text)
        used += len(text)
    return formatted
