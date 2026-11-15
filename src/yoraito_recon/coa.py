"""Chart of Accounts mapping for yoraito-recon."""

from __future__ import annotations

import uuid
from typing import Any

from .models import COAMapping


def _gen_id() -> str:
    return str(uuid.uuid4())[:8]


def suggest_mapping(source_a_accounts: list[str], source_b_accounts: list[str]) -> list[dict]:
    """Suggest COA mappings based on name similarity.

    Returns list of {source_a, source_b, confidence, reason} dicts.
    """
    suggestions = []
    for acct_a in source_a_accounts:
        best_match = None
        best_score = 0.0
        for acct_b in source_b_accounts:
            score = _account_similarity(acct_a, acct_b)
            if score > best_score:
                best_score = score
                best_match = acct_b

        if best_match and best_score > 0.3:
            suggestions.append({
                "source_a": acct_a,
                "source_b": best_match,
                "confidence": round(best_score, 3),
                "reason": "name_similarity" if best_score > 0.7 else "partial_match",
            })
    return suggestions


def _account_similarity(name_a: str, name_b: str) -> float:
    """Simple account name similarity."""
    a = name_a.strip().lower()
    b = name_b.strip().lower()
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.8

    # Word overlap
    words_a = set(a.replace("-", " ").replace("_", " ").split())
    words_b = set(b.replace("-", " ").replace("_", " ").split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union) if union else 0.0


def create_mapping(source_a_account: str, source_b_account: str, unified_account: str) -> COAMapping:
    """Create a COA mapping."""
    return COAMapping(
        id=_gen_id(),
        source_a_account=source_a_account,
        source_b_account=source_b_account,
        unified_account=unified_account,
    )


def apply_mapping(transactions: list, mapping: dict[str, str]) -> list:
    """Apply COA mapping to transactions. Returns new list with unified account codes."""
    result = []
    for t in transactions:
        new_t = t  # Transaction is not frozen, but we create a copy conceptually
        if hasattr(t, "account_code") and t.account_code in mapping:
            t.account_code = mapping[t.account_code]
        result.append(t)
    return result
