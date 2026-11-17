"""N-way matching engine for yoraito-recon.

Supports reconciliation across any number of sources (2-way, 3-way, 4-way, N-way).
A transaction can appear in multiple sources.

Phases (each runs only on what earlier phases left unmatched):
1. Exact       - shared reference/invoice number + amount + date within tolerance.
2. Fuzzy       - amount + date within tolerance + similar vendor/description. Candidate pairs are
                 ranked globally (best score first), so the result does not depend on row order.
3. Partial     - one transaction equals the sum of several in another source
                 (one payment -> many invoices, or many payments -> one invoice).
4. Combination - several transactions in one source equal the sum of several in another
                 (many-to-many). Only attempted between items with a similar vendor and close dates.

Amounts are compared with a small epsilon so that ``100.10`` vs ``100.11`` is within a ``0.01`` tolerance
despite floating-point representation. By default signs must agree; ``ignore_sign=True`` compares absolute
values (useful when a GL credit is the bank's debit). ``MatchType.RULE`` is not produced.
"""

from __future__ import annotations

import re
import uuid
from bisect import bisect_left, bisect_right
from datetime import datetime
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations

from .models import (
    Transaction, MatchGroup, MatchGroupMember, MatchType,
    Exception_, ExceptionType,
)

# Default tolerances
DEFAULT_AMOUNT_TOLERANCE = 0.01
DEFAULT_DATE_TOLERANCE_DAYS = 3
DEFAULT_VENDOR_SIMILARITY = 0.8

# Bounds for the subset searches (keep worst-case run time predictable).
MAX_PARTIAL_CANDIDATES = 25
MAX_PARTIAL_SIZE = 6
MAX_COMBO_POOL = 20      # candidates considered per side for many-to-many
MAX_COMBO_SIDE = 3       # max transactions per side for many-to-many

_EPS = 1e-9

_LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
    "plc", "gmbh", "sa", "pvt", "pty", "lp", "llp", "the",
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _normalize_ref(ref: str) -> str:
    return ref.strip().lower().replace(" ", "").replace("-", "").replace("#", "")


def _normalize_vendor(vendor: str) -> str:
    return vendor.strip().lower()


def _canonical_vendor(vendor: str) -> str:
    """Lower-case, drop punctuation and legal suffixes ('Acme Corp.' and 'ACME Corporation' -> 'acme')."""
    words = re.sub(r"[^a-z0-9 ]+", " ", (vendor or "").lower()).split()
    core = [w for w in words if w not in _LEGAL_SUFFIXES]
    return " ".join(core or words)


@lru_cache(maxsize=200_000)
def _ordinal(date_str: str) -> int | None:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date().toordinal()
    except (ValueError, TypeError):
        return None


def _date_diff_days(date_a: str, date_b: str) -> int:
    oa, ob = _ordinal(date_a), _ordinal(date_b)
    if oa is None or ob is None:
        return 9999
    return abs(oa - ob)


def _vendor_similarity(vendor_a: str, vendor_b: str) -> float:
    """0..1 similarity of two vendor names (1.0 = same name once punctuation/legal suffixes are ignored)."""
    a = _canonical_vendor(vendor_a)
    b = _canonical_vendor(vendor_b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    score = 0.0
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 3 and short in long_:
        score = 0.8
    words_a, words_b = set(a.split()), set(b.split())
    union = words_a | words_b
    if union:
        score = max(score, len(words_a & words_b) / len(union))
    return round(max(score, SequenceMatcher(None, a, b).ratio()), 4)


def _amt_diff(a: float, b: float, ignore_sign: bool) -> float:
    return abs(abs(a) - abs(b)) if ignore_sign else abs(a - b)


def _amt_ok(a: float, b: float, tolerance: float, ignore_sign: bool) -> bool:
    return _amt_diff(a, b, ignore_sign) <= tolerance + _EPS


def _amount_key(t: Transaction, ignore_sign: bool) -> float:
    return abs(t.amount) if ignore_sign else t.amount


def _label(t: Transaction) -> str:
    """Human-readable name for a transaction in messages: its reference, else its vendor/description."""
    if t.reference:
        return t.reference
    text = t.vendor or t.description
    return f'"{text}"' if text else t.id


def _group_id() -> str:
    return f"mg_{uuid.uuid4().hex[:8]}"


def _member(t: Transaction) -> MatchGroupMember:
    return MatchGroupMember(transaction_id=t.id, source_id=t.source_id)


def _unmatched(sources: list[list[Transaction]], used_ids: list[set[str]]) -> dict[str, list[Transaction]]:
    return {f"source_{i}": [t for t in txns if t.id not in used_ids[i]] for i, txns in enumerate(sources)}


class _DateIndex:
    """Transactions of one source sorted by date, for fast 'within N days of X' lookups."""

    def __init__(self, txns: list[Transaction]):
        items = sorted(((o, t.id, t) for t in txns if (o := _ordinal(t.date)) is not None),
                       key=lambda x: (x[0], x[1]))
        self.ords = [i[0] for i in items]
        self.txns = [i[2] for i in items]

    def window(self, center: int, days: int) -> list[Transaction]:
        return self.txns[bisect_left(self.ords, center - days):bisect_right(self.ords, center + days)]


# --------------------------------------------------------------------------
# Phase 1: exact
# --------------------------------------------------------------------------

def exact_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    used_ids: list[set[str]] | None = None,
    ignore_sign: bool = False,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 1: match on a shared (normalised) reference, then confirm amount and date.

    A group is created when 2 or more sources hold a transaction with the same reference
    whose amounts and dates agree. In a 3-way run a group may span only 2 of the 3 sources.
    When several candidates fit, the one closest in date wins.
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
                    best, best_key = None, None
                    for t_b in ref_indices[b][ref_key]:
                        if t_b.id in used_ids[b]:
                            continue
                        if not _amt_ok(t_a.amount, t_b.amount, amount_tolerance, ignore_sign):
                            continue
                        days = _date_diff_days(t_a.date, t_b.date)
                        if days > date_tolerance_days:
                            continue
                        key = (days, _amt_diff(t_a.amount, t_b.amount, ignore_sign), t_b.id)
                        if best_key is None or key < best_key:
                            best, best_key = t_b, key
                    if best is not None:
                        picked.append((b, best))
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

def _fuzzy_score(a: Transaction, b: Transaction, amount_tolerance: float, date_tolerance_days: int,
                 vendor_threshold: float, ignore_sign: bool) -> float | None:
    """Score a candidate pair, or None if it fails amount/date/vendor requirements."""
    if not _amt_ok(a.amount, b.amount, amount_tolerance, ignore_sign):
        return None
    days = _date_diff_days(a.date, b.date)
    if days > date_tolerance_days:
        return None
    vendor_sim = _vendor_similarity(a.vendor, b.vendor)
    if vendor_sim < vendor_threshold:
        return None
    date_score = 1.0 - (days / max(date_tolerance_days, 1))
    return date_score * 0.3 + 0.4 + vendor_sim * 0.3


def fuzzy_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
    used_ids: list[set[str]] | None = None,
    ignore_sign: bool = False,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 2: amount within tolerance, date within tolerance, vendor similarity >= threshold.

    All qualifying pairs across all source pairs are scored and assigned best-first, so a
    transaction goes to its best partner rather than to whichever row happens to come first.
    A group never holds two transactions of the same source, and every member must qualify
    with every other member. Group confidence is the mean of its pairwise scores.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]

    pool = [[t for t in src if t.id not in used_ids[i]] for i, src in enumerate(sources)]
    pair_score: dict[tuple[str, str], float] = {}
    pairs: list[tuple[float, int, Transaction, int, Transaction]] = []

    for i in range(num_sources):
        for j in range(i + 1, num_sources):
            by_amount = sorted(pool[j], key=lambda t: _amount_key(t, ignore_sign))
            keys = [_amount_key(t, ignore_sign) for t in by_amount]
            for a in pool[i]:
                k = _amount_key(a, ignore_sign)
                lo = bisect_left(keys, k - amount_tolerance - 2 * _EPS)
                hi = bisect_right(keys, k + amount_tolerance + 2 * _EPS)
                for b in by_amount[lo:hi]:
                    s = _fuzzy_score(a, b, amount_tolerance, date_tolerance_days,
                                     vendor_similarity_threshold, ignore_sign)
                    if s is None:
                        continue
                    pair_score[(a.id, b.id)] = pair_score[(b.id, a.id)] = s
                    pairs.append((s, i, a, j, b))

    pairs.sort(key=lambda p: (-p[0], p[2].id, p[4].id))

    group_of: dict[str, dict] = {}
    groups_data: list[dict] = []
    for s, i, a, j, b in pairs:
        ga, gb = group_of.get(a.id), group_of.get(b.id)
        if ga is None and gb is None:
            g = {"members": {i: a, j: b}, "scores": [s]}
            groups_data.append(g)
            group_of[a.id] = group_of[b.id] = g
        elif (ga is None) != (gb is None):
            g, new, new_idx = (gb, a, i) if ga is None else (ga, b, j)
            if new_idx in g["members"]:
                continue
            scores = []
            for m in g["members"].values():
                sc = pair_score.get((m.id, new.id))
                if sc is None:
                    break
                scores.append(sc)
            else:
                g["members"][new_idx] = new
                g["scores"].extend(scores)
                group_of[new.id] = g

    match_groups: list[MatchGroup] = []
    for g in groups_data:
        members = [g["members"][k] for k in sorted(g["members"])]
        for k, t in g["members"].items():
            used_ids[k].add(t.id)
        match_groups.append(MatchGroup(
            id=_group_id(),
            match_type=MatchType.FUZZY,
            confidence=round(sum(g["scores"]) / len(g["scores"]), 3),
            match_criteria={"amount": True, "date": True, "vendor": True},
            members=[_member(t) for t in members],
        ))

    return match_groups, _unmatched(sources, used_ids)


# --------------------------------------------------------------------------
# Phase 3: partial / one-to-many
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
        if abs(remaining) <= tolerance + _EPS:
            return len(chosen) >= 2
        if len(chosen) >= max_size:
            return False
        for i in range(start, len(cands)):
            amount = abs(cands[i].amount)
            if amount > remaining + tolerance + _EPS:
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
    ignore_sign: bool = False,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 3: one transaction equals the sum of 2+ transactions in another source.

    Runs in both directions (anchor/other pairs are ordered), so it covers one payment ->
    many invoices and many payments -> one invoice. Candidates must be within the date
    tolerance of the anchor.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]
    match_groups: list[MatchGroup] = []
    indexes = [_DateIndex([t for t in src if t.id not in used_ids[i]]) for i, src in enumerate(sources)]

    for anchor_idx in range(num_sources):
        for other_idx in range(num_sources):
            if other_idx == anchor_idx:
                continue
            for t_anchor in [t for t in sources[anchor_idx] if t.id not in used_ids[anchor_idx]]:
                if t_anchor.id in used_ids[anchor_idx]:
                    continue
                center = _ordinal(t_anchor.date)
                if center is None:
                    continue
                sign = 1 if t_anchor.amount >= 0 else -1
                limit = abs(t_anchor.amount) + amount_tolerance + _EPS
                pool = [
                    t for t in indexes[other_idx].window(center, date_tolerance_days)
                    if t.id not in used_ids[other_idx]
                    and (ignore_sign or (1 if t.amount >= 0 else -1) == sign)
                    and abs(t.amount) <= limit
                ]
                if len(pool) < 2:
                    continue
                pool.sort(key=lambda t: (abs(_ordinal(t.date) - center), t.id))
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
# Phase 4: combination / many-to-many
# --------------------------------------------------------------------------

def _cents(t: Transaction) -> int:
    return int(round(abs(t.amount) * 100))


def combination_match_nway(
    sources: list[list[Transaction]],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
    used_ids: list[set[str]] | None = None,
    ignore_sign: bool = False,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Phase 4: 2-3 transactions in one source sum to 2-3 transactions in another source.

    Because coincidental sums are likely in large data sets, every transaction involved must have a
    similar vendor to the seed transaction and a date within the tolerance of it. Between two sources only.
    """
    num_sources = len(sources)
    if used_ids is None:
        used_ids = [set() for _ in range(num_sources)]
    match_groups: list[MatchGroup] = []
    tol_cents = int(round(amount_tolerance * 100))

    for a_idx in range(num_sources):
        for b_idx in range(a_idx + 1, num_sources):
            index_a = _DateIndex([t for t in sources[a_idx] if t.id not in used_ids[a_idx]])
            index_b = _DateIndex([t for t in sources[b_idx] if t.id not in used_ids[b_idx]])
            seeds = sorted((t for t in sources[a_idx] if t.id not in used_ids[a_idx]),
                           key=lambda t: (t.date, t.id))
            for seed in seeds:
                if seed.id in used_ids[a_idx]:
                    continue
                center = _ordinal(seed.date)
                if center is None or _cents(seed) == 0:
                    continue
                seed_sign = 1 if seed.amount >= 0 else -1

                def compatible(t: Transaction, used: set[str]) -> bool:
                    return (t.id not in used and t.id != seed.id and _cents(t) > 0
                            and (ignore_sign or (1 if t.amount >= 0 else -1) == seed_sign)
                            and _vendor_similarity(seed.vendor, t.vendor) >= vendor_similarity_threshold)

                near = lambda t: (abs(_ordinal(t.date) - center), t.id)  # noqa: E731
                pool_a = sorted((t for t in index_a.window(center, date_tolerance_days)
                                 if compatible(t, used_ids[a_idx])), key=near)[:MAX_COMBO_POOL - 1]
                pool_b = sorted((t for t in index_b.window(center, date_tolerance_days)
                                 if compatible(t, used_ids[b_idx])), key=near)[:MAX_COMBO_POOL]
                if not pool_a or len(pool_b) < 2:
                    continue

                b_entries = []
                for k in range(2, MAX_COMBO_SIDE + 1):
                    for subset in combinations(pool_b, k):
                        b_entries.append((sum(_cents(t) for t in subset), k, subset))
                b_entries.sort(key=lambda e: (e[0], e[1], [t.id for t in e[2]]))
                b_sums = [e[0] for e in b_entries]

                found = None
                for k in range(1, MAX_COMBO_SIDE):
                    for extra in combinations(pool_a, k):
                        subset_a = (seed,) + extra
                        total_a = sum(_cents(t) for t in subset_a)
                        lo = bisect_left(b_sums, total_a - tol_cents)
                        hi = bisect_right(b_sums, total_a + tol_cents)
                        if lo < hi:
                            best = min(b_entries[lo:hi], key=lambda e: (e[1], abs(e[0] - total_a)))
                            found = (subset_a, best[2])
                            break
                    if found:
                        break
                if not found:
                    continue
                subset_a, subset_b = found
                for t in subset_a:
                    used_ids[a_idx].add(t.id)
                for t in subset_b:
                    used_ids[b_idx].add(t.id)
                match_groups.append(MatchGroup(
                    id=_group_id(),
                    match_type=MatchType.COMBINATION,
                    confidence=0.7,
                    match_criteria={"combination": True, "amount": True, "date": True, "vendor": True},
                    members=[_member(t) for t in subset_a] + [_member(t) for t in subset_b],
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
    ignore_sign: bool = False,
) -> tuple[list[MatchGroup], dict[str, list[Transaction]]]:
    """Run all matching phases across N sources.

    Returns: (all_match_groups, unmatched_per_source) where the unmatched dict is keyed
    ``source_0``, ``source_1`` ... in the order the sources were passed.
    """
    used_ids: list[set[str]] = [set() for _ in range(len(sources))]
    all_groups: list[MatchGroup] = []

    groups, _ = exact_match_nway(sources, amount_tolerance, date_tolerance_days, used_ids, ignore_sign)
    all_groups.extend(groups)
    groups, _ = fuzzy_match_nway(sources, amount_tolerance, date_tolerance_days,
                                 vendor_similarity_threshold, used_ids, ignore_sign)
    all_groups.extend(groups)
    groups, _ = partial_match_nway(sources, amount_tolerance, date_tolerance_days, used_ids, ignore_sign)
    all_groups.extend(groups)
    groups, _ = combination_match_nway(sources, amount_tolerance, date_tolerance_days,
                                       vendor_similarity_threshold, used_ids, ignore_sign)
    all_groups.extend(groups)

    return all_groups, _unmatched(sources, used_ids)


def generate_exceptions_nway(
    sources: list[list[Transaction]],
    unmatched: dict[str, list[Transaction]],
    all_groups: list[MatchGroup],
    amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
    vendor_similarity_threshold: float = DEFAULT_VENDOR_SIMILARITY,
    ignore_sign: bool = False,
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
                    diff = _amt_diff(t.amount, o.amount, ignore_sign)
                    if diff > max(1.0, 0.01 * abs(t.amount)):
                        continue
                    conf = 0.5 if diff <= amount_tolerance + _EPS else 0.3
                    if _date_diff_days(t.date, o.date) <= 7:
                        conf += 0.2
                    if _vendor_similarity(t.vendor, o.vendor) > 0.5:
                        conf += 0.2
                    if conf > best_conf:
                        best, best_conf = o, conf

            label = _label(t)
            where = f"{t.amount:,.2f} on {t.date or 'unknown date'}"
            exc_type = ExceptionType.UNMATCHED
            reason = f"No counterpart found for {label} ({where}) in {t.source_id}."
            if best is not None:
                diff = _amt_diff(t.amount, best.amount, ignore_sign)
                days = _date_diff_days(t.date, best.date)
                other_label = _label(best)
                if diff > amount_tolerance + _EPS:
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
