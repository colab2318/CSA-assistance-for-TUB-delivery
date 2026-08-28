"""Pydantic schema for the Speaker Script and validators for sentence/bullet bounds."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

_SENTENCE_RE = re.compile(r"[.!?]+(?:\s|$)")
_BANNED_TERMS = {
    "revolutionary",
    "game-changing",
    "game changing",
    "best-in-class",
    "world-class",
    "cutting-edge",
    "next-generation",
    "next generation",
    "unparalleled",
    "groundbreaking",
}


def _count_sentences(text: str) -> int:
    text = text.strip()
    if not text:
        return 0
    return len([s for s in _SENTENCE_RE.split(text) if s.strip()])


def _no_banned(text: str) -> None:
    lowered = text.lower()
    for term in _BANNED_TERMS:
        if term in lowered:
            raise ValueError(f"banned hype term: {term!r}")


class SpeakerScript(BaseModel):
    """Validated Speaker Script payload appended to a slide's notes."""

    customer_facing_explanation: str = Field(min_length=1)
    key_benefits: list[str] = Field(min_length=3, max_length=6)
    practical_customer_example: str = Field(min_length=1)

    @field_validator("customer_facing_explanation")
    @classmethod
    def _explanation_bounds(cls, v: str) -> str:
        n = _count_sentences(v)
        if not 2 <= n <= 4:
            raise ValueError(f"customer_facing_explanation must be 2-4 sentences (got {n})")
        _no_banned(v)
        return v.strip()

    @field_validator("practical_customer_example")
    @classmethod
    def _example_bounds(cls, v: str) -> str:
        n = _count_sentences(v)
        if not 1 <= n <= 3:
            raise ValueError(f"practical_customer_example must be 1-3 sentences (got {n})")
        _no_banned(v)
        return v.strip()

    @field_validator("key_benefits")
    @classmethod
    def _bullets_bounds(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        for b in v:
            b = b.strip().lstrip("-•* ").strip()
            if not b:
                raise ValueError("empty bullet")
            if len(b.split()) > 25:
                raise ValueError(f"bullet exceeds 25 words: {b!r}")
            if any(c in b for c in ("**", "__", "\n")):
                raise ValueError("bullets must be plain text, single line, no markdown")
            _no_banned(b)
            cleaned.append(b)
        return cleaned

    def render(self) -> str:
        """Render the canonical block appended to slide notes."""
        bullets = "\n".join(f"- {b}" for b in self.key_benefits)
        return (
            "--- Speaker Script ---\n"
            "Customer-Facing Explanation:\n"
            f"{self.customer_facing_explanation}\n\n"
            "Key Benefits:\n"
            f"{bullets}\n\n"
            "Practical Customer Example:\n"
            f"{self.practical_customer_example}\n"
        )
