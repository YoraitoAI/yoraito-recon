"""Project knowledge for the chat assistant: retrieval over ``knowledge/help.md`` (the "RAG" part).

The help file is split into sections (one per ``## `` heading). ``search`` ranks them against a question with BM25 and returns the best few,
which the chat shows to the model as *help excerpts*, so answers about how the app works come from the project's own text instead of the
model's memory. It is a plain keyword search: no embeddings, no vector database, no network, so it works offline and in the desktop
installer. The knowledge folder must be packaged with the app (see ``desktop/tool.json``).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

HELP_FILE = Path(__file__).resolve().parent / "knowledge" / "help.md"
_STOP = frozenset("""a an and are as at be but by can could do does did for from how i if in into is it its me my of on or our so than that the their
them then there these they this to us was we what when where which who why will with would you your please tell show give about""".split())
TITLE_WEIGHT = 3          # a word in the heading counts this many times


@dataclass(frozen=True)
class Section:
    title: str
    text: str


def tokens(text: str) -> list[str]:
    """Lower-case words with a light plural/ending stem, minus filler words."""
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in _STOP:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if len(w) > len(suffix) + 3 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        if len(w) > 4 and w.endswith("e"):          # approve / approved / approval share a stem
            w = w[:-1]
        out.append(w)
    return out


@lru_cache(maxsize=1)
def sections() -> tuple[Section, ...]:
    """The help sections, parsed once. Empty if the file is missing (the chat still works, just without excerpts)."""
    try:
        raw = HELP_FILE.read_text(encoding="utf-8")
    except OSError:
        return ()
    parts = re.split(r"^## +", raw, flags=re.MULTILINE)[1:]      # [0] is the file's own preamble
    out = []
    for part in parts:
        title, _, body = part.partition("\n")
        if body.strip():
            out.append(Section(title.strip(), body.strip()))
    return tuple(out)


@lru_cache(maxsize=1)
def _index():
    docs = []
    for s in sections():
        t = tokens(s.title) * TITLE_WEIGHT + tokens(s.text)
        tf: dict[str, int] = {}
        for w in t:
            tf[w] = tf.get(w, 0) + 1
        docs.append((tf, len(t)))
    n = len(docs)
    df: dict[str, int] = {}
    for tf, _ in docs:
        for w in tf:
            df[w] = df.get(w, 0) + 1
    idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
    avg = (sum(length for _, length in docs) / n) if n else 1
    return docs, idf, avg


def search(query: str, k: int = 3, min_score: float = 2.5) -> list[tuple[Section, float]]:
    """The ``k`` best sections for ``query`` with their BM25 score, best first; weak matches are dropped.

    A section must also score at least a third of the best one, so one strong hit is not padded with noise.
    """
    q = tokens(query)
    docs, idf, avg = _index()
    if not q or not docs:
        return []
    k1, b = 1.5, 0.75
    scored = []
    for sec, (tf, length) in zip(sections(), docs):
        score = 0.0
        for w in set(q):
            f = tf.get(w)
            if f:
                score += idf.get(w, 0.0) * f * (k1 + 1) / (f + k1 * (1 - b + b * length / avg))
        if score >= min_score:
            scored.append((sec, score))
    scored.sort(key=lambda x: -x[1])
    if not scored:
        return []
    top = scored[0][1]
    return [(s, sc) for s, sc in scored[:k] if sc >= top / 3]
