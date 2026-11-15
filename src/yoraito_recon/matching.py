"""Matching engine for yoraito-recon.

Phases:
1. Exact match (shared reference/invoice number)
2. Fuzzy match (amount + date + vendor, configurable tolerance)
3. Partial payment handling (one payment → multiple invoices)
4. Combination matching (multiple small → one large)
5. Rule-based matching (user-defined rules)
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from .models import (
    Transaction, Match, MatchType, MatchStatus,
    Exception_, ExceptionType, ExceptionStatus,
)

# Default tolerances
DEFAULT_AMOUNT_TOLERANCE = 0.01  # $0.01
DEFAULT_DATE_TOLERANCE_DAYS = 3
DEFAULT_VENDOR_SIMILARITY = 0.8


def _normalize_ref(ref: str) -> str:
    """Normalize a reference for comparison."""
    return ref.strip().lower().replace(" ", "").replace("-", "").replace("#", "")


def _normalize_vendor(vendor: str) -> str:
    """Normalize vendor name for comparison."""
    return vendor.strip().lower()


def _date_diff_days(date_a: str, date_b: str) -> int:
    """Days between two ISO date strings."""
    try:
        da = datetime.strptime(date_a, "%Y-%m-%d").date()
        db = datetime.strptime(date_b, "%Y-%m-%d").date()
        return abs((da - db).days)
    except (ValueError, TypeError):
        return 9999


def _vendor_similarity(vendor_a: str, vendor_b: str) -> float:
    """Simple vendor name similarity (0.0 to 1.0)."""
    a = _normalize_vendor(vendor_a)
    b = _normalize_vendor(vendor_b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # Simple: check if one contains the other
    if a in b or b in a:
        return 0.8
    # Levenshtein-like simple similarity
    # Use set intersection of words
    words_a = set(a.split())
    words_b = set(b.split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union) if union else 0.0


def _gen_id() -> str:
    return str(uuid.uuid4())[:8]


def exact_match(
    transactions_a: list[Transaction],
    transactions_b: list[Transaction],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Phase 1: Exact match on shared reference/invoice number.

    Matches transactions where:
    - Reference numbers match (normalized) AND
    - Amounts match (within tolerance) AND
    - Dates are within tolerance

    Returns: (matches, unmatched_a, unmatched_b)
    """
    matches = []
    used_a = set()
    used_b = set()

    # Index by normalized reference
    b_by_ref = {}
    for t in transactions_b:
        if t.reference:
            key = _normalize_ref(t.reference)
            b_by_ref.setdefault(key, []).append(t)

    for t_a in transactions_a:
        if not t_a.reference:
            continue
        ref_key = _normalize_ref(t_a.reference)
        if ref_key not in b_by_ref:
            continue

        for t_b in b_by_ref[ref_key]:
            if t_b.id in used_b:
                continue
            # Check amount tolerance
            if abs(t_a.amount - t_b.amount) <= amount_tolerance:
                # Check date tolerance
                if _date_diff_days(t_a.date, t_b.date) <= date_tolerance_days:
                    match = Match(
                        id=_gen_id(),
                        source_a_id=t_a.id,
                        source_b_id=t_b.id,
                        match_type=MatchType.EXACT,
                        confidence=1.0,
                        match_criteria={"reference": True, "amount": True, "date": True},
                    )
                    matches.append(match)
                    used_a.add(t_a.id)
                    used_b.add(t_b.id)
                    break

    unmatched_a = [t for t in transactions_a if t.id not in used_a]
    unmatched_b = [t for t in transactions_b if t.id not in used_b]

    return matches, unmatched_a, unmatched_b


def fuzzy_match(
    transactions_a: list[Transaction],
    transactions_b: list[Transaction],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
    already_matched_a: set[str] | None = None,
    already_matched_b: set[str] | None = None,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Phase 2: Fuzzy match on amount + date + vendor.

    Matches transactions where:
    - Amounts match (within tolerance) AND
    - Dates are within tolerance AND
    - Vendor similarity >= threshold

    Returns: (matches, unmatched_a, unmatched_b)
    """
    already_matched_a = already_matched_a or set()
    already_matched_b = already_matched_b or set()

    matches = []
    used_a = set(already_matched_a)
    used_b = set(already_matched_b)

    unmatched_a_list = [t for t in transactions_a if t.id not in used_a]
    unmatched_b_list = [t for t in transactions_b if t.id not in used_b]

    for t_a in unmatched_a_list:
        best_match = None
        best_score = 0.0

        for t_b in unmatched_b_list:
            if t_b.id in used_b:
                continue

            # Amount check
            if abs(t_a.amount - t_b.amount) > amount_tolerance:
                continue

            # Date check
            if _date_diff_days(t_a.date, t_b.date) > date_tolerance_days:
                continue

            # Vendor similarity
            vendor_sim = _vendor_similarity(t_a.vendor, t_b.vendor)
            if vendor_sim < vendor_similarity_threshold:
                continue

            # Calculate confidence
            date_score = 1.0 - (_date_diff_days(t_a.date, t_b.date) / max(date_tolerance_days, 1))
            amount_score = 1.0  # already passed tolerance
            confidence = (date_score * 0.3 + amount_score * 0.4 + vendor_sim * 0.3)

            if confidence > best_score:
                best_score = confidence
                best_match = t_b

        if best_match:
            match = Match(
                id=_gen_id(),
                source_a_id=t_a.id,
                source_b_id=best_match.id,
                match_type=MatchType.FUZZY,
                confidence=round(best_score, 3),
                match_criteria={
                    "amount": abs(t_a.amount - best_match.amount) <= amount_tolerance,
                    "date": _date_diff_days(t_a.date, best_match.date) <= date_tolerance_days,
                    "vendor": _vendor_similarity(t_a.vendor, best_match.vendor) >= vendor_similarity_threshold,
                },
            )
            matches.append(match)
            used_a.add(t_a.id)
            used_b.add(best_match.id)

    unmatched_a = [t for t in transactions_a if t.id not in used_a]
    unmatched_b = [t for t in transactions_b if t.id not in used_b]

    return matches, unmatched_a, unmatched_b


def partial_match(
    transactions_a: list[Transaction],
    transactions_b: list[Transaction],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    already_matched_a: set[str] | None = None,
    already_matched_b: set[str] | None = None,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Phase 3: Partial payment handling.

    One payment can match multiple invoices (or vice versa).
    E.g., one $1000 payment → two $500 invoices.

    Returns: (matches, unmatched_a, unmatched_b)
    """
    already_matched_a = already_matched_a or set()
    already_matched_b = already_matched_b or set()

    matches = []
    used_a = set(already_matched_a)
    used_b = set(already_matched_b)

    # Try: one transaction in A matches multiple in B (or vice versa)
    # For each unmatched A, try to find a combination of B's that sum to A's amount
    unmatched_a_list = [t for t in transactions_a if t.id not in used_a]
    unmatched_b_list = [t for t in transactions_b if t.id not in used_b]

    for t_a in unmatched_a_list:
        # Try to find B transactions that sum to t_a.amount
        remaining = t_a.amount
        combo_b = []
        for t_b in unmatched_b_list:
            if t_b.id in used_b:
                continue
            if _date_diff_days(t_a.date, t_b.date) > date_tolerance_days:
                continue
            if t_b.amount <= remaining + amount_tolerance:
                combo_b.append(t_b)
                remaining -= t_b.amount
                if abs(remaining) <= amount_tolerance:
                    break

        if combo_b and abs(remaining) <= amount_tolerance and len(combo_b) > 1:
            for t_b in combo_b:
                match = Match(
                    id=_gen_id(),
                    source_a_id=t_a.id,
                    source_b_id=t_b.id,
                    match_type=MatchType.PARTIAL,
                    confidence=0.85,
                    match_criteria={"partial": True, "amount": True, "date": True},
                )
                matches.append(match)
                used_b.add(t_b.id)
            used_a.add(t_a.id)

    # Also try: one B matches multiple A's
    for t_b in unmatched_b_list:
        if t_b.id in used_b:
            continue
        remaining = t_b.amount
        combo_a = []
        for t_a in unmatched_a_list:
            if t_a.id in used_a:
                continue
            if _date_diff_days(t_a.date, t_b.date) > date_tolerance_days:
                continue
            if t_a.amount <= remaining + amount_tolerance:
                combo_a.append(t_a)
                remaining -= t_a.amount
                if abs(remaining) <= amount_tolerance:
                    break

        if combo_a and abs(remaining) <= amount_tolerance and len(combo_a) > 1:
            for t_a in combo_a:
                match = Match(
                    id=_gen_id(),
                    source_a_id=t_a.id,
                    source_b_id=t_b.id,
                    match_type=MatchType.PARTIAL,
                    confidence=0.85,
                    match_criteria={"partial": True, "amount": True, "date": True},
                )
                matches.append(match)
                used_a.add(t_a.id)
            used_b.add(t_b.id)

    unmatched_a = [t for t in transactions_a if t.id not in used_a]
    unmatched_b = [t for t in transactions_b if t.id not in used_b]

    return matches, unmatched_a, unmatched_b


def run_matching(
    transactions_a: list[Transaction],
    transactions_b: list[Transaction],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
) -> tuple[list[Match], list[Transaction], list[Transaction]]:
    """Run all matching phases in order.

    Phase 1: Exact match (reference number)
    Phase 2: Fuzzy match (amount + date + vendor)
    Phase 3: Partial payment handling

    Returns: (all_matches, unmatched_a, unmatched_b)
    """
    all_matches = []

    # Phase 1: Exact
    matches, unmatched_a, unmatched_b = exact_match(
        transactions_a, transactions_b, amount_tolerance, date_tolerance_days
    )
    all_matches.extend(matches)

    # Phase 2: Fuzzy (on remaining unmatched)
    matches, unmatched_a, unmatched_b = fuzzy_match(
        unmatched_a, unmatched_b, amount_tolerance, date_tolerance_days,
        vendor_similarity_threshold, set(m.id for m in []), set()
    )
    # Fix: track matched IDs properly
    matched_a_ids = {m.source_a_id for m in all_matches}
    matched_b_ids = {m.source_b_id for m in all_matches}
    matches, unmatched_a, unmatched_b = fuzzy_match(
        transactions_a, transactions_b, amount_tolerance, date_tolerance_days,
        vendor_similarity_threshold, matched_a_ids, matched_b_ids
    )
    all_matches.extend(matches)

    # Phase 3: Partial (on remaining unmatched)
    matched_a_ids = {m.source_a_id for m in all_matches}
    matched_b_ids = {m.source_b_id for m in all_matches}
    matches, unmatched_a, unmatched_b = partial_match(
        transactions_a, transactions_b, amount_tolerance, date_tolerance_days,
        matched_a_ids, matched_b_ids
    )
    all_matches.extend(matches)

    # Final unmatched
    matched_a_ids = {m.source_a_id for m in all_matches}
    matched_b_ids = {m.source_b_id for m in all_matches}
    final_unmatched_a = [t for t in transactions_a if t.id not in matched_a_ids]
    final_unmatched_b = [t for t in transactions_b if t.id not in matched_b_ids]

    return all_matches, final_unmatched_a, final_unmatched_b


def generate_exceptions(
    transactions_a: list[Transaction],
    transactions_b: list[Transaction],
    unmatched_a: list[Transaction],
    unmatched_b: list[Transaction],
    all_matches: list[Match],
) -> list[Exception_]:
    """Generate exceptions for unmatched items and suggest matches."""
    exceptions = []

    # Unmatched in A
    for t in unmatched_a:
        # Find best suggested match in B
        best_suggestion = None
        best_confidence = 0.0
        for t_b in transactions_b:
            if t_b.id in {m.source_b_id for m in all_matches}:
                continue
            # Simple suggestion: same amount or close
            if abs(t.amount - t_b.amount) < 1.0:
                conf = 0.5
                if _date_diff_days(t.date, t_b.date) <= 7:
                    conf += 0.2
                if _vendor_similarity(t.vendor, t_b.vendor) > 0.5:
                    conf += 0.2
                if conf > best_confidence:
                    best_confidence = conf
                    best_suggestion = t_b

        exc = Exception_(
            id=_gen_id(),
            transaction_id=t.id,
            type=ExceptionType.UNMATCHED_A,
            suggested_match_id=best_suggestion.id if best_suggestion else None,
            confidence=best_confidence if best_suggestion else None,
            reason=f"Transaction {t.reference or t.id} in source A not matched",
        )
        exceptions.append(exc)

    # Unmatched in B
    for t in unmatched_b:
        best_suggestion = None
        best_confidence = 0.0
        for t_a in transactions_a:
            if t_a.id in {m.source_a_id for m in all_matches}:
                continue
            if abs(t.amount - t_a.amount) < 1.0:
                conf = 0.5
                if _date_diff_days(t.date, t_a.date) <= 7:
                    conf += 0.2
                if _vendor_similarity(t.vendor, t_a.vendor) > 0.5:
                    conf += 0.2
                if conf > best_confidence:
                    best_confidence = conf
                    best_suggestion = t_a

        exc = Exception_(
            id=_gen_id(),
            transaction_id=t.id,
            type=ExceptionType.UNMATCHED_B,
            suggested_match_id=best_suggestion.id if best_suggestion else None,
            confidence=best_confidence if best_suggestion else None,
            reason=f"Transaction {t.reference or t.id} in source B not matched",
        )
        exceptions.append(exc)

    return exceptions
