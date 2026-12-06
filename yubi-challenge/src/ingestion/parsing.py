"""Speaker normalisation and plain-text transcript parsing."""
from __future__ import annotations

import re

from src.models.domain import Turn

_SPEAKER_ALIASES = {
    "agent": "agent", "ai": "agent", "bot": "agent", "assistant": "agent", "rep": "agent",
    "representative": "agent", "operator": "agent", "voicebot": "agent", "voice agent": "agent",
    "customer": "customer", "caller": "customer", "user": "customer", "client": "customer",
    "human": "customer", "system": "system",
}
_LABEL_RE = re.compile(r"^\s*(?P<label>[A-Za-z][A-Za-z ]{0,14}?)\s*:\s*(?P<text>.*)$")


def normalize_speaker(label: object) -> tuple[str, bool]:
    """Return (canonical_speaker, recognised). Missing / unknown labels become 'unknown'."""
    if not isinstance(label, str) or not label.strip():
        return "unknown", False
    canonical = _SPEAKER_ALIASES.get(label.strip().lower())
    return (canonical, True) if canonical else ("unknown", False)


def parse_transcript_text(transcript: str) -> list[Turn]:
    """Parse 'Agent: ...\nCustomer: ...' text. Lines without a known label continue the previous
    turn; text before any label becomes an 'unknown' speaker turn (never dropped)."""
    turns: list[tuple[str, list[str]]] = []
    for line in transcript.splitlines():
        if not line.strip():
            continue
        match = _LABEL_RE.match(line)
        if match and match.group("label").strip().lower() in _SPEAKER_ALIASES:
            speaker = _SPEAKER_ALIASES[match.group("label").strip().lower()]
            turns.append((speaker, [match.group("text").strip()]))
        elif turns:
            turns[-1][1].append(line.strip())
        else:
            turns.append(("unknown", [line.strip()]))
    return [Turn(speaker=s, text=" ".join(p).strip()) for s, p in turns if " ".join(p).strip()]
