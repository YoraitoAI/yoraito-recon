"""Chart-of-accounts mapping suggestions.

Given two lists of account labels (e.g. 'GL' accounts and 'subledger' accounts) propose a
one-to-one mapping. Deterministic string matching only - no AI involved. Suggestions are
proposals for a human to confirm.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

_CODE_PREFIX = re.compile(r"^\s*([0-9][0-9.\-]*)\s*[-:–]?\s*(.*)$")
_NOISE = re.compile(r"[^a-z0-9 ]+")
_MIN_CONFIDENCE = 0.6


def _split(label: str) -> tuple[str, str]:
    """'1000 - Cash at Bank' -> ('1000', 'cash at bank'); 'Cash' -> ('', 'cash')."""
    m = _CODE_PREFIX.match(label)
    code, name = (m.group(1), m.group(2)) if m else ("", label)
    return code.strip(), _NOISE.sub(" ", name.lower()).strip()


def _score(a: tuple[str, str], b: tuple[str, str]) -> tuple[float, str]:
    code_a, name_a = a
    code_b, name_b = b
    if name_a and name_a == name_b:
        return (1.0, "same name") if not (code_a and code_b and code_a != code_b) else (0.9, "same name, different code")
    if code_a and code_a == code_b:
        return 0.95, "same account code"
    if not name_a or not name_b:
        return 0.0, ""
    words_a, words_b = set(name_a.split()), set(name_b.split())
    jaccard = len(words_a & words_b) / len(words_a | words_b)
    ratio = SequenceMatcher(None, name_a, name_b).ratio()
    if name_a in name_b or name_b in name_a:
        ratio = max(ratio, 0.8)
    score = min(max(jaccard, ratio), 0.99)  # only an identical name may claim 1.0
    return round(score, 2), f"similar names ({score:.0%})"


def suggest_mapping(accounts_a: list[str], accounts_b: list[str]) -> list[dict]:
    """Suggest a one-to-one mapping from ``accounts_a`` to ``accounts_b``.

    Returns dicts ``{source_a, source_b, confidence, reason}`` sorted by confidence (highest
    first). Pairs below 0.6 confidence are not suggested. Each account is used at most once.
    """
    parsed_a = [(label, _split(label)) for label in accounts_a if label.strip()]
    parsed_b = [(label, _split(label)) for label in accounts_b if label.strip()]

    candidates = []
    for ia, (label_a, pa) in enumerate(parsed_a):
        for ib, (label_b, pb) in enumerate(parsed_b):
            score, reason = _score(pa, pb)
            if score >= _MIN_CONFIDENCE:
                candidates.append((score, ia, ib, label_a, label_b, reason))

    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    used_a: set[int] = set()
    used_b: set[int] = set()
    out = []
    for score, ia, ib, label_a, label_b, reason in candidates:
        if ia in used_a or ib in used_b:
            continue
        used_a.add(ia)
        used_b.add(ib)
        out.append({"source_a": label_a, "source_b": label_b, "confidence": score, "reason": reason})
    return out
