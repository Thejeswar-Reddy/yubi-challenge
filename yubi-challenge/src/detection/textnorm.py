"""Offset-preserving text folding so evasion tricks (zero-width characters, full-width digits,
Arabic-Indic digits, compatibility forms, leetspeak) cannot hide content, while reported spans
still point into the ORIGINAL text."""
from __future__ import annotations

import unicodedata

_LEET = {"@": "a", "$": "s", "0": "o", "1": "i", "3": "e", "5": "s", "7": "t", "!": "i"}
_LEET_TABLE = str.maketrans(_LEET)

IndexMap = list[int] | None


def fold(text: str, leet: bool = False) -> tuple[str, IndexMap]:
    """Return (folded_text, index_map). index_map[i] = original index of folded char i
    (None means identity, used on the ASCII fast path)."""
    if text.isascii():
        return (text.lower().translate(_LEET_TABLE) if leet else text), None
    out: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(text):
        category = unicodedata.category(ch)
        if category == "Cf":  # zero-width space/joiner, soft hyphen, bidi marks ...
            continue
        if category == "Nd" and not ch.isascii():
            piece = str(unicodedata.digit(ch, ""))  # Arabic-Indic, Devanagari, full-width ...
        else:
            piece = unicodedata.normalize("NFKC", ch)
        for c in piece:
            if leet:
                lowered = c.lower()
                c = (lowered if len(lowered) == 1 else c).translate(_LEET_TABLE)
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def map_span(index_map: IndexMap, start: int, end: int) -> tuple[int, int]:
    """Map a [start, end) span in folded text back to the original text."""
    if index_map is None or not index_map:
        return start, end
    return index_map[start], index_map[max(start, end - 1)] + 1


def sentence_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Bounds of the sentence containing [start, end) (delimiters: . ! ? ; newline)."""
    left = max((text.rfind(d, 0, start) for d in ".!?;\n"), default=-1)
    rights = [p for p in (text.find(d, end) for d in ".!?;\n") if p != -1]
    return left + 1, (min(rights) + 1 if rights else len(text))
