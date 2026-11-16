"""N-way matching engine for yoraito-recon.

Supports reconciliation across any number of sources (2-way, 3-way, 4-way, N-way).
A transaction can appear in multiple sources.

Phases (each runs only on what earlier phases left unmatched):
1. Exact   - shared reference/invoice number + amount + date within tolerance.
2. Fuzzy   - amount + date within tolerance + similar vendor/description.
3. Partial - one transaction equals the sum of several in another source
             (one payment -> many invoices, or many payments -> one invoice).

``MatchType.COMBINATION`` and ``MatchType.RULE`` exist in the model but are not produced.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from .models import (
    Transaction, MatchGroup, MatchGroupMember, MatchType,
    Exception_, ExceptionType,
)

# Default tolerances
DEFAULT_AMOUNT_TOLERANCE = 0.01
DEFAULT_DATE_TOLERANCE_DAYS = 3
DEFAULT_VENDOR_SIMILARITY = 0.8

# Bounds for the partial-payment subset search (keeps worst case predictable).
MAX_PARTIAL_CANDIDATES = 25
MAX_PARTIAL_SIZE = 6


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


def _group_id() -> str:
    return f"mg_{uuid.uuid4().hex[:8]}"


def _member(t: Transaction) -> MatchGroupMember:
    return MatchGroupMember(transaction_id=t.id, source_id=t.source_id)


def _unmatched(sources: list[list[Transaction]], used_ids: list[set[str]]) -> dict[str, list[Transaction]]:
    return {f"source_{i}": [t for t in txns if t.id not in used_ids[i]] for i, txns in enumerate(sources)}


# --------------------------------------------------------------------------
# Phase 1: exact
# --------------------------------------------------------------------------

def exact_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    used_ids: list[set[str]] | None = None,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 1: match on a shared (normalised) reference, then confirm amount and date.

    A group is created when 2 or more sources hold a transaction with the same reference
    whose amounts and dates agree. In a 3-way run a group may span only 2 of the 3 sources.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]
    match_groups: list[MatchGroup] = []

    ref_indices: list[dict[str, list[Transaction]]] = []
    for i, src_txns in enumerate(sources):
        idx: dict[str, list[Transaction]] = {}
        for t in src_txns:
            if t.reference and t.id not in used_ids[i]:
                idx.setdefault(_normalize_ref(t.reference), []).append(t)
        ref_indices.append(idx)

    all_refs = sorted({k for idx in ref_indices for k in idx if k})

    for ref_key in all_refs:
        holders = [i for i, idx in enumerate(ref_indices) if ref_key in idx]
        if len(holders) < 2:
            continue
        for pos, a in enumerate(holders):
            for t_a in ref_indices[a][ref_key]:
                if t_a.id in used_ids[a]:
                    continue
                picked = [(a, t_a)]
                for b in holders[pos + 1:]:
                    for t_b in ref_indices[b][ref_key]:
                        if t_b.id in used_ids[b]:
                            continue
                        if abs(t_a.amount - t_b.amount) <= amount_tolerance and \
                           _date_diff_days(t_a.date, t_b.date) <= date_tolerance_days:
                            picked.append((b, t_b))
                            break
                if len(picked) >= 2:
                    for idx_, t in picked:
                        used_ids[idx_].add(t.id)
                    match_groups.append(MatchGroup(
                        id=_group_id(),
                        match_type=MatchType.EXACT,
                        confidence=1.0,
                        match_criteria={"reference": True, "amount": True, "date": True},
                        members=[_member(t) for _, t in picked],
                    ))

    return match_groups, _unmatched(sources, used_ids)


# --------------------------------------------------------------------------
# Phase 2: fuzzy
# --------------------------------------------------------------------------

def fuzzy_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
    used_ids: list[set[str]] | None = None,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 2: amount within tolerance, date within tolerance, vendor similarity >= threshold.

    Group confidence is the mean of the per-source best-candidate scores.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]
    match_groups: list[MatchGroup] = []

    for anchor_idx in range(num_sources):
        for t_a in [t for t in sources[anchor_idx] if t.id not in used_ids[anchor_idx]]:
            members = [_member(t_a)]
            scores: list[float] = []

            for other_idx in range(num_sources):
                if other_idx == anchor_idx:
                    continue
                best, best_score = None, 0.0
                for t_b in sources[other_idx]:
                    if t_b.id in used_ids[other_idx]:
                        continue
                    if abs(t_a.amount - t_b.amount) > amount_tolerance:
                        continue
                    days = _date_diff_days(t_a.date, t_b.date)
                    if days > date_tolerance_days:
                        continue
                    vendor_sim = _vendor_similarity(t_a.vendor, t_b.vendor)
                    if vendor_sim < vendor_similarity_threshold:
                        continue
                    date_score = 1.0 - (days / max(date_tolerance_days, 1))
                    score = date_score * 0.3 + 0.4 + vendor_sim * 0.3
                    if score > best_score:
                        best, best_score = t_b, score
                if best is not None:
                    members.append(_member(best))
                    used_ids[other_idx].add(best.id)
                    scores.append(best_score)

            if scores:
                used_ids[anchor_idx].add(t_a.id)
                match_groups.append(MatchGroup(
                    id=_group_id(),
                    match_type=MatchType.FUZZY,
                    confidence=round(sum(scores) / len(scores), 3),
                    match_criteria={"amount": True, "date": True, "vendor": True},
                    members=members,
                ))

    return match_groups, _unmatched(sources, used_ids)


# --------------------------------------------------------------------------
# Phase 3: partial / many-to-one
# --------------------------------------------------------------------------

def _find_combination(target: float, candidates: list[Transaction], tolerance: float,
                      max_size: int = MAX_PARTIAL_SIZE) -> list[Transaction] | None:
    """Find 2..max_size candidates whose amounts sum to ``target`` (same sign) within tolerance.

    Depth-first subset-sum over candidates sorted by size, with pruning. Deterministic.
    """
    want = abs(target)
    cands = sorted((c for c in candidates if abs(c.amount) > tolerance), key=lambda c: -abs(c.amount))
    chosen: list[Transaction] = []

    def dfs(start: int, remaining: float) -> bool:
        if abs(remaining) <= tolerance:
            return len(chosen) >= 2
        if len(chosen) >= max_size:
            return False
        for i in range(start, len(cands)):
            amount = abs(cands[i].amount)
            if amount > remaining + tolerance:
                continue
            chosen.append(cands[i])
            if dfs(i + 1, remaining - amount):
                return True
            chosen.pop()
        return False

    return list(chosen) if dfs(0, want) else None


def partial_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    used_ids: list[set[str]] | None = None,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 3: one transaction equals the sum of 2+ transactions in another source.

    Runs in both directions (anchor/other pairs are ordered), so it covers one payment ->
    many invoices and many payments -> one invoice.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]
    match_groups: list[MatchGroup] = []

    for anchor_idx in range(num_sources):
        for other_idx in range(num_sources):
            if other_idx == anchor_idx:
                continue
            for t_anchor in [t for t in sources[anchor_idx] if t.id not in used_ids[anchor_idx]]:
                if t_anchor.id in used_ids[anchor_idx]:
                    continue
                sign = 1 if t_anchor.amount >= 0 else -1
                pool = [
                    t for t in sources[other_idx]
                    if t.id not in used_ids[other_idx]
                    and (1 if t.amount >= 0 else -1) == sign
                    and abs(t.amount) <= abs(t_anchor.amount) + amount_tolerance
                    and _date_diff_days(t_anchor.date, t.date) <= date_tolerance_days
                ]
                pool.sort(key=lambda t: (_date_diff_days(t_anchor.date, t.date), t.id))
                combo = _find_combination(t_anchor.amount, pool[:MAX_PARTIAL_CANDIDATES], amount_tolerance)
                if not combo:
                    continue
                used_ids[anchor_idx].add(t_anchor.id)
                for t in combo:
                    used_ids[other_idx].add(t.id)
                match_groups.append(MatchGroup(
                    id=_group_id(),
                    match_type=MatchType.PARTIAL,
                    confidence=0.85,
                    match_criteria={"partial": True, "amount": True, "date": True},
                    members=[_member(t_anchor)] + [_member(t) for t in combo],
                ))

    return match_groups, _unmatched(sources, used_ids)


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

def run_matching_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Run all matching phases across N sources.

    Returns: (all_match_groups, unmatched_per_source) where the unmatched dict is keyed
    ``source_0``, ``source_1`` ... in the order the sources were passed.
    """
    used_ids: list[set[str]] = [set() for _ in range(len(sources))]
    all_groups: list[MatchGroup] = []

    groups, _ = exact_match_nway(sources, amount_tolerance, date_tolerance_days, used_ids)
    all_groups.extend(groups)
    groups, _ = fuzzy_match_nway(sources, amount_tolerance, date_tolerance_days,
                                 vendor_similarity_threshold, used_ids)
    all_groups.extend(groups)
    groups, _ = partial_match_nway(sources, amount_tolerance, date_tolerance_days, used_ids)
    all_groups.extend(groups)

    return all_groups, _unmatched(sources, used_ids)


def generate_exceptions_nway(
    sources: list[list[Transaction]],
    unmatched: dict[str, list[Transaction]],
    all_groups: list[MatchGroup],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
) -> list[Exception_]:
    """Create one exception per unmatched transaction, with the best near-miss as a suggestion.

    Exception ids are derived from the transaction id (``exc_<txn id>``) so re-running the
    matcher yields the same id for the same leftover item.
    """
    matched_ids = {m.transaction_id for g in all_groups for m in g.members}
    exceptions: list[Exception_] = []

    for i, _ in enumerate(sources):
        for t in unmatched.get(f"source_{i}", []):
            best, best_conf = None, 0.0
            for j, other_txns in enumerate(sources):
                if j == i:
                    continue
                for o in other_txns:
                    if o.id in matched_ids:
                        continue
                    diff = abs(t.amount - o.amount)
                    if diff > max(1.0, 0.01 * abs(t.amount)):
                        continue
                    conf = 0.5 if diff <= amount_tolerance else 0.3
                    if _date_diff_days(t.date, o.date) <= 7:
                        conf += 0.2
                    if _vendor_similarity(t.vendor, o.vendor) > 0.5:
                        conf += 0.2
                    if conf > best_conf:
                        best, best_conf = o, conf

            label = t.reference or t.id
            where = f"{t.amount:,.2f} on {t.date or 'unknown date'}"
            exc_type = ExceptionType.UNMATCHED
            reason = f"No counterpart found for {label} ({where}) in {t.source_id}."
            if best is not None:
                diff = abs(t.amount - best.amount)
                days = _date_diff_days(t.date, best.date)
                other_label = best.reference or best.id
                if diff > amount_tolerance:
                    exc_type = ExceptionType.AMOUNT_MISMATCH
                    reason = (f"{label} ({where}) is close to {other_label} in {best.source_id} "
                              f"but the amounts differ by {diff:,.2f}.")
                elif days > date_tolerance_days:
                    exc_type = ExceptionType.DATE_MISMATCH
                    shown = f"{days} days" if days < 9999 else "an unknown number of days"
                    reason = (f"{label} ({where}) has the same amount as {other_label} in {best.source_id} "
                              f"but the dates are {shown} apart (tolerance {date_tolerance_days}).")
                elif _vendor_similarity(t.vendor, best.vendor) < vendor_similarity_threshold:
                    exc_type = ExceptionType.VENDOR_MISMATCH
                    reason = (f"{label} ({where}) matches {other_label} in {best.source_id} on amount and date "
                              f"but the names differ ('{t.vendor}' vs '{best.vendor}').")

            exceptions.append(Exception_(
                id=f"exc_{t.id}",
                transaction_id=t.id,
                source_id=t.source_id,
                type=exc_type,
                suggested_matches=[best.id] if best else [],
                confidence=round(best_conf, 2) if best else None,
                reason=reason,
            ))

    return exceptions
