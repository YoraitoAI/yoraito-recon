"""Probabilistic matching with Splink (optional: ``pip install "yoraito-recon[probabilistic]"``).

The rule-based fuzzy pass uses hand-tuned weights (amount, date, vendor). Splink instead *learns* from your own
data how much each kind of evidence is worth - the Fellegi-Sunter model used for record linkage:

* how much more likely two records are to be the same payment when the vendor names agree, when the references
  are one typo apart, when they share words in the description, when the dates are 0 / 1 / N days apart ...
* it also discounts evidence that is cheap: agreeing on a very common vendor says less than agreeing on a rare one.

Each candidate pair gets a calibrated **match probability**; pairs above a threshold are linked best-first.
Amount and date tolerances stay hard limits, exactly as in the rules engine.

A pair is only accepted when the vendor name, reference or description words also support it - amount and date
alone are not enough (round amounts recur between unrelated parties).

Splink is a *scorer*. It does not replace the exact pass (a shared reference is already conclusive), nor the
partial / combination passes (subset sums are arithmetic, not similarity). It also needs enough records to learn
from; with too little data :func:`probabilistic_available_for` says so and the caller falls back to the rules.

``find_possible_duplicates`` uses the same machinery within a single source to flag double-posted items.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Iterable

from .matching import _canonical_vendor, _normalize_ref, _ordinal
from .models import Transaction

# Below this many records on the smaller side there is too little data to learn weights from.
MIN_RECORDS = 25
MAX_U_PAIRS = 2_000_000
MIN_SUPPORT = 1.0            # match weight (log2) a name/reference/description field must reach to corroborate a pair

_STOPWORDS = {
    "the", "and", "for", "inc", "llc", "ltd", "corp", "company", "payment", "pmt", "pay", "ach", "wire", "transfer",
    "invoice", "inv", "ref", "deposit", "debit", "credit", "purchase", "online", "card", "check", "cheque", "from", "to",
    "neft", "imps", "upi", "rtgs", "icic", "icici", "hdfc", "sbin", "axis", "bank", "branch", "pvt", "fund",
}


class ProbabilisticUnavailable(RuntimeError):
    """Splink is missing, or this data cannot be scored probabilistically (the caller falls back to rules)."""


def is_installed() -> bool:
    try:
        import splink  # noqa: F401
        return True
    except ImportError:
        return False


def version() -> str | None:
    try:
        import splink
        return getattr(splink, "__version__", None)
    except ImportError:
        return None


def probabilistic_available_for(sources: list[list[Transaction]]) -> str | None:
    """None if probabilistic matching can run on these sources, else the reason it cannot."""
    if not is_installed():
        return 'Splink is not installed (pip install "yoraito-recon[probabilistic]")'
    smallest = min((len(s) for s in sources), default=0)
    if smallest < MIN_RECORDS:
        return f"too little data to learn from (needs at least {MIN_RECORDS} records per source, smallest has {smallest})"
    return None


# --------------------------------------------------------------------------
# data preparation
# --------------------------------------------------------------------------

def _tokens(t: Transaction) -> list[str] | None:
    words = re.findall(r"[a-z0-9]+", f"{t.vendor} {t.description}".lower())
    out = sorted({w for w in words if len(w) >= 3 and w not in _STOPWORDS})
    return out or None


def _frame(txns: Iterable[Transaction], ignore_sign: bool, bucket_width: float) -> list[dict]:
    rows = []
    for t in txns:
        amount = abs(t.amount) if ignore_sign else t.amount
        order = _ordinal(t.date)
        rows.append({
            "unique_id": t.id,
            "amount": float(amount),
            "amt_bucket": int(math.floor(amount / bucket_width)),
            "date": t.date if order is not None else None,
            "date_ord": order if order is not None else -10**7,
            "vendor_c": _canonical_vendor(t.vendor) or None,
            "ref_c": _normalize_ref(t.reference) or None,
            "tokens": _tokens(t),
        })
    return rows


def _date_thresholds(date_tolerance_days: int) -> list[int]:
    return sorted({0, 1, int(date_tolerance_days)}) if date_tolerance_days >= 1 else [0]


def _comparisons(amount_tolerance: float, date_tolerance_days: int):
    import splink.comparison_level_library as cll
    import splink.comparison_library as cl

    thresholds = _date_thresholds(date_tolerance_days)
    amount_levels = [cll.NullLevel("amount"), cll.AbsoluteDifferenceLevel("amount", 0.0049)]
    if amount_tolerance > 0.0049:
        amount_levels.append(cll.AbsoluteDifferenceLevel("amount", amount_tolerance + 1e-9))
    amount_levels.append(cll.ElseLevel())
    return [
        cl.JaroWinklerAtThresholds("vendor_c", [0.92, 0.8]),
        cl.JaroWinklerAtThresholds("ref_c", [0.9]),
        cl.ArrayIntersectAtSizes("tokens", [2, 1]),
        cl.AbsoluteDateDifferenceAtThresholds("date", input_is_string=True, metrics=["day"] * len(thresholds),
                                              thresholds=thresholds),
        cl.CustomComparison(comparison_levels=amount_levels, output_column_name="amount",
                            comparison_description="amount difference"),
    ]


def _blocking_rules(amount_tolerance: float, date_tolerance_days: int, bucket_width: float):
    """Hard limits: amount within tolerance and date within tolerance. Neighbouring amount buckets are
    scanned so a pair straddling a bucket edge is not missed."""
    from splink import block_on  # noqa: F401  (kept for symmetry with training rules)
    gate = (f"abs(l.amount - r.amount) <= {amount_tolerance + 1e-9} "
            f"and abs(l.date_ord - r.date_ord) <= {int(date_tolerance_days)}")
    return [f"l.amt_bucket = r.amt_bucket and {gate}",
            f"l.amt_bucket = r.amt_bucket + 1 and {gate}",
            f"l.amt_bucket + 1 = r.amt_bucket and {gate}"]


def _bucket_width(amount_tolerance: float) -> float:
    return max(amount_tolerance * 2.0, 0.01)


# --------------------------------------------------------------------------
# training
# --------------------------------------------------------------------------

def _train(linker, em_rules: list, seed: int = 7) -> None:
    """Learn u from random pairs (almost all are non-matches) and m by EM on blocked pairs.

    A training rule that produces no record pairs (e.g. blocking on an exactly equal vendor name when no two
    names are identical, as with customer names vs bank narratives) is skipped; training fails only if none work.
    """
    linker.training.estimate_u_using_random_sampling(max_pairs=MAX_U_PAIRS, seed=seed)
    trained = 0
    last_error: Exception | None = None
    for rule in em_rules:
        try:
            linker.training.estimate_parameters_using_expectation_maximisation(rule, estimate_without_term_frequencies=True)
            trained += 1
        except Exception as e:      # EMTrainingException: the rule generated no pairs
            last_error = e
    if not trained:
        raise ProbabilisticUnavailable(f"no usable training pairs ({type(last_error).__name__ if last_error else 'none'})")


def _new_linker(frames: list[list[dict]], names: list[str], link_type: str, comparisons, blocking_rules,
                prior: float):
    from splink import DuckDBAPI, Linker, SettingsCreator

    logging.getLogger("splink").setLevel(logging.ERROR)
    db_api = DuckDBAPI()
    tables = [db_api.register(rows, dataset_display_name=name) for rows, name in zip(frames, names)]
    settings = SettingsCreator(
        link_type=link_type,
        comparisons=comparisons,
        blocking_rules_to_generate_predictions=blocking_rules,
        probability_two_random_records_match=prior,
        retain_matching_columns=False,
        retain_intermediate_calculation_columns=True,
        max_iterations=20,
    )
    return Linker(tables, settings, log_level=logging.ERROR)


# --------------------------------------------------------------------------
# linking across sources
# --------------------------------------------------------------------------

_EVIDENCE_LABELS = {"mw_vendor_c": "vendor name", "mw_ref_c": "reference", "mw_tokens": "description words",
                    "mw_date": "date", "mw_amount": "amount"}


def score_pairs(
    sources: list[list[Transaction]],
    amount_tolerance: float,
    date_tolerance_days: int,
    min_probability: float = 0.7,
    ignore_sign: bool = False,
    only_ids: set[str] | None = None,
) -> tuple[list[tuple[float, int, Transaction, int, Transaction, dict]], list[str]]:
    """Match probability for every candidate pair (within tolerances) of every pair of sources.

    For each pair of sources a model is trained on all the given records of both. If ``only_ids`` is given, only
    pairs where BOTH transactions are in that set are returned (used to rescue what the rules left unmatched).

    Returns ``(pairs, skipped)``: ``pairs`` are ``(probability, i, txn_i, j, txn_j, evidence)`` with probability
    >= ``min_probability`` (``evidence`` maps each field to its match weight, log2: positive supports the match);
    ``skipped`` lists reasons for source pairs that were too small to train on.
    Raises :class:`ProbabilisticUnavailable` if Splink is missing or no source pair could be scored.
    """
    if not is_installed():
        raise ProbabilisticUnavailable('Splink is not installed (pip install "yoraito-recon[probabilistic]")')

    from splink import block_on
    width = _bucket_width(amount_tolerance)
    pairs: list[tuple[float, int, Transaction, int, Transaction, dict]] = []
    skipped: list[str] = []
    scored_any = False
    try:
        for i in range(len(sources)):
            for j in range(i + 1, len(sources)):
                a, b = sources[i], sources[j]
                reason = probabilistic_available_for([a, b])
                if reason:
                    skipped.append(f"sources {i + 1} and {j + 1}: {reason}")
                    continue
                by_id = {t.id: (k, t) for k, src in ((i, a), (j, b)) for t in src}
                prior = min(0.5, max(1e-6, 0.9 / max(len(a), len(b))))
                linker = _new_linker(
                    [_frame(a, ignore_sign, width), _frame(b, ignore_sign, width)], [f"s{i}", f"s{j}"],
                    "link_only", _comparisons(amount_tolerance, date_tolerance_days),
                    _blocking_rules(amount_tolerance, date_tolerance_days, width), prior)
                _train(linker, [block_on("amt_bucket"), block_on("vendor_c"), block_on("date")])
                scored_any = True
                for row in linker.inference.predict(threshold_match_probability=min_probability).as_record_list():
                    left, right = by_id.get(row["unique_id_l"]), by_id.get(row["unique_id_r"])
                    if not left or not right or left[0] == right[0]:
                        continue
                    if only_ids is not None and (row["unique_id_l"] not in only_ids or row["unique_id_r"] not in only_ids):
                        continue
                    (ki, ti), (kj, tj) = sorted((left, right), key=lambda x: x[0])
                    evidence = {label: round(float(row[col]), 1) for col, label in _EVIDENCE_LABELS.items()
                                if row.get(col) is not None}
                    # Same amount and a nearby date is NOT evidence on its own (round amounts such as 50,000 recur between
                    # unrelated parties): require the vendor name, reference or description words to support the match.
                    if not any(evidence.get(k, 0.0) > MIN_SUPPORT for k in ("vendor name", "reference", "description words")):
                        continue
                    pairs.append((float(row["match_probability"]), ki, ti, kj, tj, evidence))
    except ProbabilisticUnavailable:
        raise
    except Exception as e:  # Splink raises many kinds of errors on degenerate data; never break a reconciliation
        raise ProbabilisticUnavailable(f"Splink could not be trained on this data ({type(e).__name__}: {e})") from e
    if not scored_any:
        raise ProbabilisticUnavailable("; ".join(skipped) or "nothing to score")
    return pairs, skipped


# --------------------------------------------------------------------------
# duplicates within one source
# --------------------------------------------------------------------------

def find_possible_duplicates(txns: list[Transaction], min_probability: float = 0.9,
                             date_tolerance_days: int = 3) -> list[dict]:
    """Pairs inside ONE source that are probably the same item entered twice.

    Uses Splink when installed and the source is large enough; otherwise a deterministic rule
    (same amount and same normalised vendor or reference, dates within the tolerance).
    Each result: ``{"a": Transaction, "b": Transaction, "probability": float, "method": str}``.
    """
    if is_installed() and len(txns) >= MIN_RECORDS:
        try:
            return _splink_duplicates(txns, min_probability, date_tolerance_days)
        except Exception:  # fall through to the rule
            pass
    return _rule_duplicates(txns, date_tolerance_days)


def _rule_duplicates(txns: list[Transaction], date_tolerance_days: int) -> list[dict]:
    from .matching import _date_diff_days
    buckets: dict[int, list[Transaction]] = {}
    for t in txns:
        buckets.setdefault(int(round(t.amount * 100)), []).append(t)
    out = []
    for group in buckets.values():
        for x in range(len(group)):
            for y in range(x + 1, len(group)):
                a, b = group[x], group[y]
                same_ref = bool(a.reference) and _normalize_ref(a.reference) == _normalize_ref(b.reference)
                same_vendor = bool(_canonical_vendor(a.vendor)) and _canonical_vendor(a.vendor) == _canonical_vendor(b.vendor)
                if (same_ref or same_vendor) and _date_diff_days(a.date, b.date) <= date_tolerance_days:
                    out.append({"a": a, "b": b, "probability": 0.95 if same_ref else 0.85, "method": "rule"})
    return out


def _splink_duplicates(txns: list[Transaction], min_probability: float, date_tolerance_days: int) -> list[dict]:
    import splink.comparison_library as cl
    from splink import block_on

    thresholds = _date_thresholds(date_tolerance_days)
    comparisons = [
        cl.JaroWinklerAtThresholds("vendor_c", [0.92, 0.8]),
        cl.JaroWinklerAtThresholds("ref_c", [0.9]),
        cl.ArrayIntersectAtSizes("tokens", [2, 1]),
        cl.AbsoluteDateDifferenceAtThresholds("date", input_is_string=True, metrics=["day"] * len(thresholds),
                                              thresholds=thresholds),
    ]
    rules = [f"l.amt_bucket = r.amt_bucket and abs(l.amount - r.amount) <= 0.0049 "
             f"and abs(l.date_ord - r.date_ord) <= {int(date_tolerance_days)}"]
    by_id = {t.id: t for t in txns}
    prior = min(0.5, max(1e-6, 2.0 / len(txns)))
    linker = _new_linker([_frame(txns, False, 0.01)], ["src"], "dedupe_only", comparisons, rules, prior)
    linker.training.estimate_u_using_random_sampling(max_pairs=MAX_U_PAIRS, seed=7)
    linker.training.estimate_parameters_using_expectation_maximisation(block_on("amt_bucket"),
                                                                      estimate_without_term_frequencies=True)
    out = []
    for row in linker.inference.predict(threshold_match_probability=min_probability).as_record_list():
        a, b = by_id.get(row["unique_id_l"]), by_id.get(row["unique_id_r"])
        if a and b:
            out.append({"a": a, "b": b, "probability": float(row["match_probability"]), "method": "splink"})
    return out
