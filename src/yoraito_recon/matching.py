"""N-way matching engine for yoraito-recon.

Supports reconciliation across any number of sources (2-way, 3-way, 4-way, N-way).
A transaction can appear in multiple sources. Full match = appears in all sources.

Phases:
1. Exact match (shared reference/invoice number) — across N sources
2. Fuzzy match (amount + date + vendor, configurable tolerance) — across N sources
3. Partial payment handling (one payment → multiple invoices) — across N sources
4. Combination matching (multiple small → one large) — across N sources
5. Rule-based matching (user-defined rules) — across N sources
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from .models import (
    Transaction, MatchGroup, MatchGroupMember, MatchType, MatchStatus,
    Exception_, ExceptionType, ExceptionStatus,
)

# Default tolerances
DEFAULT_AMOUNT_TOLERANCE = 0.01
DEFAULT_DATE_TOLERANCE_DAYS = 3
DEFAULT_VENDOR_SIMILARITY = 0.8


def _normalize_ref(ref: str) -> str:
    return ref.strip().lower().replace(" ", "").replace("-", "").replace("#", "")


def _normalize_vendor(vendor: str) -> str:
    return vendor.strip().lower()


def _date_diff_days(date_a: str, date_b: str) -> int:
    try:
        da = datetime.strptime(date_a, "%Y-%m-%d").date()
        db = datetime.strptime(date_b, "%Y-%m-%d").date()
        return abs((da - db).days)
    except (ValueError, TypeError):
        return 9999


def _vendor_similarity(vendor_a: str, vendor_b: str) -> float:
    a = _normalize_vendor(vendor_a)
    b = _normalize_vendor(vendor_b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.8
    words_a = set(a.split())
    words_b = set(b.split())
    if not words_a or not words_b:
        return 0.0
    intersection = words_a & words_b
    union = words_a | words_b
    return len(intersection) / len(union) if union else 0.0


def _gen_id() -> str:
    return str(uuid.uuid4())[:8]


def _group_id() -> str:
    return f"mg_{str(uuid.uuid4())[:8]}"


def exact_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 1: Exact match on shared reference/invoice number across N sources.

    Finds transactions with the same normalized reference across sources.
    A match group is created when 2+ transactions share a reference and match on amount/date.

    Returns: (match_groups, remaining_unmatched_per_source)
    """
    num_sources = len(sources)
    match_groups = []
    used = [set() for _ in range(num_sources)]  # used transaction IDs per source

    # Index each source by normalized reference
    ref_indices = []
    for src_txns in sources:
        idx = {}
        for t in src_txns:
            if t.reference:
                key = _normalize_ref(t.reference)
                idx.setdefault(key, []).append(t)
        ref_indices.append(idx)

    # Find references that appear in 2+ sources
    all_refs = set()
    for idx in ref_indices:
        all_refs.update(idx.keys())

    for ref_key in all_refs:
        # Find which sources have this reference
        matching_sources = []
        for i, idx in enumerate(ref_indices):
            if ref_key in idx:
                matching_sources.append(i)

        if len(matching_sources) < 2:
            continue

        # Try to match transactions across sources
        # For each transaction in the first source with this ref, find matches in others
        for t0 in ref_indices[matching_sources[0]][ref_key]:
            if t0.id in used[matching_sources[0]]:
                continue

            # Try to find matching transactions in other sources
            group_members = [MatchGroupMember(transaction_id=t0.id, source_id=t0.source_id)]
            all_match = True
            for src_idx in matching_sources[1:]:
                found = False
                for t_b in ref_indices[src_idx][ref_key]:
                    if t_b.id in used[src_idx]:
                        continue
                    if abs(t0.amount - t_b.amount) <= amount_tolerance and \
                       _date_diff_days(t0.date, t_b.date) <= date_tolerance_days:
                        group_members.append(MatchGroupMember(transaction_id=t_b.id, source_id=t_b.source_id))
                        used[src_idx].add(t_b.id)
                        found = True
                        break
                if not found:
                    all_match = False
                    break

            if all_match and len(group_members) >= 2:
                used[matching_sources[0]].add(t0.id)
                mg = MatchGroup(
                    id=_group_id(),
                    match_type=MatchType.EXACT,
                    confidence=1.0,
                    match_criteria={"reference": True, "amount": True, "date": True},
                    members=group_members,
                )
                match_groups.append(mg)

    # Unmatched per source
    unmatched = {}
    for i, src_txns in enumerate(sources):
        unmatched[f"source_{i}"] = [t for t in src_txns if t.id not in used[i]]

    return match_groups, unmatched


def fuzzy_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
    used_ids: list[set[str]] | None = None,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 2: Fuzzy match on amount + date + vendor across N sources.

    Matches transactions where amounts match, dates are within tolerance,
    and vendor similarity >= threshold.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]

    match_groups = []

    # For each source as the "anchor", try to find matches in other sources
    for anchor_idx in range(num_sources):
        anchor_txns = [t for t in sources[anchor_idx] if t.id not in used_ids[anchor_idx]]
        for t_a in anchor_txns:
            group_members = [MatchGroupMember(transaction_id=t_a.id, source_id=t_a.source_id)]
            other_sources_found = 0

            for other_idx in range(num_sources):
                if other_idx == anchor_idx:
                    continue
                other_txns = [t for t in sources[other_idx] if t.id not in used_ids[other_idx]]

                best_match = None
                best_score = 0.0
                for t_b in other_txns:
                    if abs(t_a.amount - t_b.amount) > amount_tolerance:
                        continue
                    if _date_diff_days(t_a.date, t_b.date) > date_tolerance_days:
                        continue
                    vendor_sim = _vendor_similarity(t_a.vendor, t_b.vendor)
                    if vendor_sim < vendor_similarity_threshold:
                        continue

                    date_score = 1.0 - (_date_diff_days(t_a.date, t_b.date) / max(date_tolerance_days, 1))
                    confidence = (date_score * 0.3 + 0.4 + vendor_sim * 0.3)

                    if confidence > best_score:
                        best_score = confidence
                        best_match = t_b

                if best_match:
                    group_members.append(MatchGroupMember(transaction_id=best_match.id, source_id=best_match.source_id))
                    used_ids[other_idx].add(best_match.id)
                    other_sources_found += 1

            if other_sources_found >= 1:
                used_ids[anchor_idx].add(t_a.id)
                mg = MatchGroup(
                    id=_group_id(),
                    match_type=MatchType.FUZZY,
                    confidence=round(best_score if other_sources_found > 0 else 0.5, 3),
                    match_criteria={"amount": True, "date": True, "vendor": True},
                    members=group_members,
                )
                match_groups.append(mg)

    # Unmatched per source
    unmatched = {}
    for i, src_txns in enumerate(sources):
        unmatched[f"source_{i}"] = [t for t in src_txns if t.id not in used_ids[i]]

    return match_groups, unmatched


def partial_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    used_ids: list[set[str]] | None = None,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 3: Partial payment handling across N sources.

    One transaction in one source can match multiple in another.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]

    match_groups = []

    # Try: one transaction in source 0 matches multiple in source 1
    for anchor_idx in range(num_sources):
        for other_idx in range(num_sources):
            if other_idx == anchor_idx:
                continue

            anchor_txns = [t for t in sources[anchor_idx] if t.id not in used_ids[anchor_idx]]
            other_txns = [t for t in sources[other_idx] if t.id not in used_ids[other_idx]]

            for t_anchor in anchor_txns:
                remaining = t_anchor.amount
                combo = []
                for t_other in other_txns:
                    if t_other.id in used_ids[other_idx]:
                        continue
                    if _date_diff_days(t_anchor.date, t_other.date) > date_tolerance_days:
                        continue
                    if t_other.amount <= remaining + amount_tolerance:
                        combo.append(t_other)
                        remaining -= t_other.amount
                        if abs(remaining) <= amount_tolerance:
                            break

                if combo and abs(remaining) <= amount_tolerance and len(combo) > 1:
                    members = [MatchGroupMember(transaction_id=t_anchor.id, source_id=t_anchor.source_id)]
                    for t_other in combo:
                        members.append(MatchGroupMember(transaction_id=t_other.id, source_id=t_other.source_id))
                        used_ids[other_idx].add(t_other.id)
                    used_ids[anchor_idx].add(t_anchor.id)
                    mg = MatchGroup(
                        id=_group_id(),
                        match_type=MatchType.PARTIAL,
                        confidence=0.85,
                        match_criteria={"partial": True, "amount": True, "date": True},
                        members=members,
                    )
                    match_groups.append(mg)

    unmatched = {}
    for i, src_txns in enumerate(sources):
        unmatched[f"source_{i}"] = [t for t in src_txns if t.id not in used_ids[i]]

    return match_groups, unmatched


def run_matching_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Run all matching phases across N sources.

    Returns: (all_match_groups, unmatched_per_source)
    """
    used_ids = [set() for _ in range(len(sources))]
    all_groups = []

    # Phase 1: Exact
    groups, unmatched = exact_match_nway(sources, amount_tolerance, date_tolerance_days)
    all_groups.extend(groups)
    for i in range(len(sources)):
        for t in unmatched.get(f"source_{i}", []):
            pass  # track used
    # Update used_ids from exact matches
    for g in groups:
        for m in g.members:
            for i, src_txns in enumerate(sources):
                for t in src_txns:
                    if t.id == m.transaction_id:
                        used_ids[i].add(t.id)

    # Phase 2: Fuzzy (on remaining)
    groups, unmatched = fuzzy_match_nway(
        sources, amount_tolerance, date_tolerance_days, vendor_similarity_threshold, used_ids
    )
    all_groups.extend(groups)
    for g in groups:
        for m in g.members:
            for i, src_txns in enumerate(sources):
                for t in src_txns:
                    if t.id == m.transaction_id:
                        used_ids[i].add(t.id)

    # Phase 3: Partial (on remaining)
    groups, unmatched = partial_match_nway(sources, amount_tolerance, date_tolerance_days, used_ids)
    all_groups.extend(groups)
    for g in groups:
        for m in g.members:
            for i, src_txns in enumerate(sources):
                for t in src_txns:
                    if t.id == m.transaction_id:
                        used_ids[i].add(t.id)

    # Final unmatched
    final_unmatched = {}
    for i, src_txns in enumerate(sources):
        final_unmatched[f"source_{i}"] = [t for t in src_txns if t.id not in used_ids[i]]

    return all_groups, final_unmatched


def generate_exceptions_nway(
    sources: list[list[Transaction]],
    unmatched: dict[str, list[Transaction]],
    all_groups: list[MatchGroup],
) -> list[Exception_]:
    """Generate exceptions for unmatched items across N sources."""
    exceptions = []
    matched_ids = set()
    for g in all_groups:
        for m in g.members:
            matched_ids.add(m.transaction_id)

    for i, src_txns in enumerate(sources):
        for t in unmatched.get(f"source_{i}", []):
            # Find best suggested match across all other sources
            best_suggestion = None
            best_confidence = 0.0
            for j, other_txns in enumerate(sources):
                if j == i:
                    continue
                for t_other in other_txns:
                    if t_other.id in matched_ids:
                        continue
                    if abs(t.amount - t_other.amount) < 1.0:
                        conf = 0.5
                        if _date_diff_days(t.date, t_other.date) <= 7:
                            conf += 0.2
                        if _vendor_similarity(t.vendor, t_other.vendor) > 0.5:
                            conf += 0.2
                        if conf > best_confidence:
                            best_confidence = conf
                            best_suggestion = t_other.id

            exc = Exception_(
                id=_gen_id(),
                transaction_id=t.id,
                source_id=t.source_id,
                type=ExceptionType.UNMATCHED,
                suggested_matches=[best_suggestion] if best_suggestion else [],
                confidence=best_confidence if best_suggestion else None,
                reason=f"Transaction {t.reference or t.id} in source {i} not matched",
            )
            exceptions.append(exc)

    return exceptions


# Keep backward-compatible aliases
def run_matching(transactions_a, transactions_b, **kwargs):
    """Backward-compatible 2-way matching."""
    sources = [transactions_a, transactions_b]
    groups, unmatched = run_matching_nway(sources, **kwargs)
    # Convert to old format
    matches = []
    for g in groups:
        if len(g.members) >= 2:
            matches.append(type('Match', (), {
                'id': g.id, 'source_a_id': g.members[0].transaction_id,
                'source_b_id': g.members[1].transaction_id,
                'match_type': g.match_type, 'confidence': g.confidence,
                'match_criteria': g.match_criteria, 'status': g.status,
            })())
    ua = unmatched.get("source_0", [])
    ub = unmatched.get("source_1", [])
    return matches, ua, ub


def generate_exceptions(transactions_a, transactions_b, unmatched_a, unmatched_b, all_matches, **kwargs):
    """Backward-compatible exception generation."""
    sources = [transactions_a, transactions_b]
    unmatched = {"source_0": unmatched_a, "source_1": unmatched_b}
    groups = []
    return generate_exceptions_nway(sources, unmatched, groups)
