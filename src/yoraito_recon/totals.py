"""Aggregate ("batch") reconciliation: compare TOTALS instead of single transactions.

Transaction matching pairs one item with one item (or a handful). Many real flows are aggregate:

* a customer pays one booking in several instalments - compare the **sum of payments per booking/deal ID**
  with the booking value (what is still outstanding?);
* a payment processor (Razorpay, Stripe, PayPal ...) pays out a **batch of ~100 payments as one bank deposit** (or as
  two or three deposits) - compare the **sum of each batch** with the bank credit(s) (net amount, after fees);
* whatever is still outstanding on a booking may have been **paid directly** to the bank - score the outstanding
  balances against the bank credits nothing else explains (names are the evidence; Splink learns their weight).

Nothing here depends on header names. The reference link uses whatever column the files share (see ``linking``);
the batch link TRIES every plausible grouping column of a file (a settlement date, a payout id, ...) and keeps the one
whose group totals actually appear as credits in the other file. Links are only reported when the data supports them,
so ordinary one-to-one files are unaffected.

Every row says which transactions it covers (``a_ids`` / ``b_ids``), so the rest of the app can tell what a total
already explains, and a row whose totals differ by less than ``tolerance_pct`` is "close", not a mismatch.
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import Any

from .matching import _normalize_ref, _ordinal
from .parser import normalize_date, infer_dayfirst

MAX_ITEMS_SHOWN = 25       # items listed per side in a row (the totals always cover all of them)
MAX_RUN = 4                # consecutive batches that may be paid out as one bank credit
MAX_SPLIT = 3              # a batch may be paid as up to this many separate credits
SPLIT_CANDIDATES = 14      # nearest credits considered when looking for a split
NEAR_MISS_RATIO = 0.25     # a bank credit within 25% of a batch total is shown as a near miss
RESIDUAL_WINDOW_DAYS = 60  # how long after a booking a direct payment may arrive
MIN_BATCH_HITS = 2         # exact-to-the-paisa group totals found as credits; a coincidence twice is vanishingly rare
DEFAULT_TOLERANCE_PCT = 0.1

ATTENTION = ("a_higher", "b_higher", "only_a", "only_b")
OK_STATUSES = ("balanced", "close")
_STATUS_ORDER = {"a_higher": 0, "b_higher": 1, "only_a": 2, "only_b": 3, "close": 4, "balanced": 5}


def _item(t: dict) -> dict:
    return {"id": t.get("id"), "date": t.get("date") or "", "amount": t.get("amount"), "reference": t.get("reference") or "",
            "note": (t.get("vendor") or t.get("description") or "")[:60]}


def _tol(amount_tolerance: float, n_items: int) -> float:
    """Tolerance for a sum of n items: the per-item tolerance plus half a cent of rounding per item."""
    return max(amount_tolerance, 0.01) + 0.005 * max(n_items, 1)


def _status(a_total: float, b_total: float, a_n: int, b_n: int, tol: float, pct: float = 0.0) -> str:
    if a_n and not b_n:
        return "only_a"
    if b_n and not a_n:
        return "only_b"
    diff = a_total - b_total
    if abs(diff) <= tol:
        return "balanced"
    if pct and abs(diff) <= pct / 100.0 * max(abs(a_total), abs(b_total)):
        return "close"
    return "a_higher" if diff > 0 else "b_higher"


def _summarise(rows: list[dict]) -> dict:
    counts = {s: 0 for s in _STATUS_ORDER}
    for r in rows:
        counts[r["status"]] += 1
    a_total = round(sum(r["a_total"] for r in rows), 2)
    b_total = round(sum(r["b_total"] for r in rows), 2)
    return {"rows": len(rows), **counts, "a_total": a_total, "b_total": b_total, "difference": round(a_total - b_total, 2)}


def _sort(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (_STATUS_ORDER[r["status"]], -abs(r["difference"]), r["key"]))


def _row(key: str, label: str, a: list[dict], b: list[dict], a_vals: list[float], b_vals: list[float],
         amount_tolerance: float, pct: float = 0.0) -> dict:
    a_total, b_total = round(sum(a_vals), 2), round(sum(b_vals), 2)
    return {
        "key": key, "label": label,
        "a_count": len(a), "a_total": a_total, "b_count": len(b), "b_total": b_total,
        "difference": round(a_total - b_total, 2),
        "status": _status(a_total, b_total, len(a), len(b), _tol(amount_tolerance, max(len(a), len(b))), pct),
        "a_items": [_item(t) for t in a[:MAX_ITEMS_SHOWN]], "a_more": max(0, len(a) - MAX_ITEMS_SHOWN),
        "b_items": [_item(t) for t in b[:MAX_ITEMS_SHOWN]], "b_more": max(0, len(b) - MAX_ITEMS_SHOWN),
        "a_ids": [t["id"] for t in a], "b_ids": [t["id"] for t in b],
    }


# --------------------------------------------------------------------------
# link 1: group by a shared reference / ID
# --------------------------------------------------------------------------

def _by_reference(rows: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for t in rows:
        key = _normalize_ref(t.get("reference") or "")
        if key:
            groups.setdefault(key, []).append(t)
    return groups


def _reference_link(a_src: dict, a_rows: list[dict], b_src: dict, b_rows: list[dict],
                    amount_tolerance: float, ignore_sign: bool, pct: float) -> dict | None:
    ga, gb = _by_reference(a_rows), _by_reference(b_rows)
    shared = set(ga) & set(gb)
    if len(shared) < 3 or len(shared) < 0.05 * min(len(ga), len(gb)):
        return None
    # only worth a link when it shows something one-to-one matching cannot: some IDs carry several items (instalments)
    multi = sum(1 for k in shared if len(ga[k]) > 1 or len(gb[k]) > 1)
    if multi < max(2, 0.1 * len(shared)):
        return None
    a_gross = any(t.get("gross_amount") is not None for t in a_rows)
    b_gross = any(t.get("gross_amount") is not None for t in b_rows)

    def value(t: dict, use_gross: bool) -> float:
        v = t["gross_amount"] if use_gross and t.get("gross_amount") is not None else t["amount"]
        return abs(v) if ignore_sign else v

    rows = []
    for key in set(ga) | set(gb):
        a, b = ga.get(key, []), gb.get(key, [])
        label = next((t.get("vendor") for t in a + b if t.get("vendor")), "")
        rows.append(_row(key, label, a, b, [value(t, a_gross) for t in a], [value(t, b_gross) for t in b],
                         amount_tolerance, pct))
    rows = _sort(rows)
    basis = ("gross amounts (before fees)" if (a_gross or b_gross) else "amounts")
    return {
        "kind": "reference",
        "title": f"{a_src['name']} vs {b_src['name']} - by reference",
        "a_source": a_src["name"], "b_source": b_src["name"],
        "a_id": a_src["id"], "b_id": b_src["id"],
        "key_label": "Reference / ID",
        "note": (f"Items in each file are grouped by their reference (ID) and the {basis} are added up. "
                 f"'{a_src['name']}' minus '{b_src['name']}' is the difference; a balanced row means the totals agree "
                 f"even if several items make up one side."),
        "summary": _summarise(rows), "rows": rows,
    }


# --------------------------------------------------------------------------
# link 2: batches. Which column of S, used to group S, makes its group totals show up as credits in T?
# --------------------------------------------------------------------------

def _amount_of(t: dict, ignore_sign: bool) -> float:
    return abs(t["amount"]) if ignore_sign else t["amount"]


def _group_columns(rows: list[dict]) -> dict[str, dict[str, list[dict]]]:
    """Every plausible grouping column of a file -> {group value: items}. A grouping column has at least two items
    per group on average (a batch), so unique ids and one-off values are excluded."""
    n = len(rows)
    cols: dict[str, dict[str, list[dict]]] = {}
    for t in rows:
        for k, v in (t.get("raw_data") or {}).items():
            if v is not None and str(v).strip():
                cols.setdefault(k, {}).setdefault(str(v).strip(), []).append(t)
    settled: dict[str, list[dict]] = {}                # a settlement date the parser already recognised is a candidate too
    for t in rows:
        if t.get("settlement_date"):
            settled.setdefault(t["settlement_date"], []).append(t)
    if settled:
        cols.setdefault("settlement_date", settled)
    return {k: g for k, g in cols.items()
            if sum(len(x) for x in g.values()) >= 0.8 * n and 2 <= len(g) <= max(2, n // 2)}


def _anchor_dates(groups: dict[str, list[dict]]) -> tuple[dict[str, str], bool]:
    """ISO anchor date per group. For a date-like column it is the date itself; otherwise the latest item date."""
    values = list(groups)
    dayfirst = infer_dayfirst(values)
    parsed = {v: normalize_date(v, dayfirst) for v in values}
    iso = {v: p for v, p in parsed.items() if _ordinal(p) is not None}
    if len(iso) >= 0.8 * len(values):
        return {v: iso.get(v, "") for v in values}, True
    return {v: max((t.get("date") or "" for t in groups[v]), default="") for v in values}, False


class _Pool:
    """Candidate credits in the other file, indexed by day, handed out at most once."""

    def __init__(self, rows: list[dict], positive: bool, ignore_sign: bool):
        self.ignore_sign = ignore_sign
        self.by_day: dict[int, list[dict]] = {}
        self.used: set[str] = set()
        self.credits = [t for t in rows if _amount_of(t, ignore_sign) != 0 and ((_amount_of(t, ignore_sign) > 0) == positive)
                        and _ordinal(t.get("date") or "") is not None]
        for t in self.credits:
            self.by_day.setdefault(_ordinal(t["date"]), []).append(t)

    def _window(self, first: str, last: str, days: int) -> list[tuple[int, dict]]:
        lo, hi = _ordinal(first) - 1, _ordinal(last) + days
        return [(day, t) for day in range(lo, hi + 1) for t in self.by_day.get(day, []) if t["id"] not in self.used]

    def find(self, total: float, first: str, last: str, n_items: int, amount_tolerance: float, days: int,
             near: bool = False, rel: float = 0.0) -> dict | None:
        tol = max(_tol(amount_tolerance, n_items), rel * abs(total))
        best, best_key = None, None
        for day, t in self._window(first, last, days):
            diff = abs(_amount_of(t, self.ignore_sign) - total)
            if diff > (NEAR_MISS_RATIO * abs(total) if near else tol):
                continue
            key = (diff, abs(day - _ordinal(last)))
            if best_key is None or key < best_key:
                best, best_key = t, key
        return best

    def find_split(self, total: float, first: str, last: str, n_items: int, amount_tolerance: float, days: int) -> list[dict] | None:
        """2-3 credits in the window that add up to ``total`` (a settlement paid out in several transfers)."""
        tol = _tol(amount_tolerance, n_items)
        cands = [t for _, t in sorted(self._window(first, last, days), key=lambda x: abs(x[0] - _ordinal(last)))][:SPLIT_CANDIDATES]
        cands = [t for t in cands if _amount_of(t, self.ignore_sign) <= total + tol]
        for k in range(2, MAX_SPLIT + 1):
            for combo in combinations(cands, k):
                if abs(sum(_amount_of(t, self.ignore_sign) for t in combo) - total) <= tol:
                    return list(combo)
        return None


MAX_PAIR_REL_PCT = 0.1     # pairing a batch with a credit tolerates at most this much; "close" is judged afterwards


def _pair_rel(pct: float) -> float:
    """Relative tolerance used to PAIR batches with credits and to discover the grouping column. Deliberately tight even
    when the user's totals tolerance is loose (2.5% for gateway fees): a loose pairing tolerance invents relationships."""
    return min(pct, MAX_PAIR_REL_PCT) / 100.0


def _batch_hits(groups: dict[str, list[dict]], anchors: dict[str, str], pool: _Pool, ignore_sign: bool,
                amount_tolerance: float, days: int, pct: float = 0.0) -> tuple[int, int]:
    """(groups whose total is found as a credit - or as 2-3 credits, within the totals tolerance -, total days between
    a group's date and its credit)."""
    hits = gap = 0
    matched: set[str] = set()
    for key, items in groups.items():
        if not anchors.get(key):
            continue
        total = sum(_amount_of(t, ignore_sign) for t in items)
        found = pool.find(total, anchors[key], anchors[key], len(items), amount_tolerance, days, rel=_pair_rel(pct))
        credits = [found] if found is not None else (pool.find_split(total, anchors[key], anchors[key], len(items),
                                                                      amount_tolerance, days) or [])
        if credits:
            pool.used.update(c["id"] for c in credits)
            hits += 1
            gap += abs((_ordinal(credits[0]["date"]) or 0) - (_ordinal(anchors[key]) or 0))
            matched.add(key)
    ordered = sorted((k for k in groups if anchors.get(k) and k not in matched), key=lambda k: (_ordinal(anchors[k]) or 0, k))
    i = 0
    while i < len(ordered):                               # a credit covering consecutive batches (weekend)
        for length in range(2, MAX_RUN + 1):
            run = ordered[i:i + length]
            if len(run) < length:
                break
            found = pool.find(sum(sum(_amount_of(t, ignore_sign) for t in groups[k]) for k in run), anchors[run[0]], anchors[run[-1]],
                              sum(len(groups[k]) for k in run), amount_tolerance, days, rel=_pair_rel(pct))
            if found is not None:
                pool.used.add(found["id"])
                hits += 1
                gap += abs((_ordinal(found["date"]) or 0) - (_ordinal(anchors[run[-1]]) or 0))
                i += length - 1
                break
        i += 1
    pool.used.clear()
    return hits, gap


def _batch_link(s_src: dict, s_rows: list[dict], t_src: dict, t_rows: list[dict],
                amount_tolerance: float, date_tolerance_days: int, ignore_sign: bool, pct: float) -> dict | None:
    total_sum = sum(_amount_of(t, ignore_sign) for t in s_rows)
    positive = total_sum >= 0
    pool = _Pool(t_rows, positive, ignore_sign)
    if not pool.credits:
        return None

    # 1) discover the grouping column: the one whose group totals are found most often as credits in the other file
    best = None
    for column, groups in _group_columns(s_rows).items():
        anchors, is_date = _anchor_dates(groups)
        hits, gap = _batch_hits(groups, anchors, pool, ignore_sign, amount_tolerance, date_tolerance_days, pct)
        # more hits wins; on a tie the column whose dates sit closest to the credits (the real settlement date, not
        # the payment date two days earlier)
        if hits >= MIN_BATCH_HITS and hits >= 0.1 * len(groups) and (best is None or (hits, -gap) > (best[0], -best[5])):
            best = (hits, column, groups, anchors, is_date, gap)
    if best is None:
        return None
    _, column, groups, anchors, is_date, _gap = best

    dates = sorted((k for k in groups if anchors.get(k)), key=lambda k: (_ordinal(anchors[k]) or 0, k))
    sums = {k: sum(_amount_of(t, ignore_sign) for t in groups[k]) for k in dates}
    rows: list[dict] = []
    matched: set[str] = set()

    def add(run: list[str], credits: list[dict], near: bool) -> None:
        items = [t for k in run for t in groups[k]]
        total = sum(sums[k] for k in run)
        label_key = " + ".join(anchors[k] if is_date else k for k in run)
        detail = f"{len(items)} item(s)" + (f", paid out as {len(credits)} credits" if len(credits) > 1 else "")
        row = _row(label_key, detail, items, credits, [total], [_amount_of(c, ignore_sign) for c in credits],
                   amount_tolerance, pct)
        row["a_total"], row["a_count"] = round(total, 2), len(items)
        row["difference"] = round(row["a_total"] - row["b_total"], 2)
        row["status"] = _status(row["a_total"], row["b_total"], len(items), len(credits), _tol(amount_tolerance, len(items)), pct)
        if near and row["status"] == "balanced":
            row["status"] = "a_higher" if row["difference"] > 0 else "b_higher"
        rows.append(row)

    days = date_tolerance_days
    for k in dates:                                       # one batch = one credit
        hit = pool.find(sums[k], anchors[k], anchors[k], len(groups[k]), amount_tolerance, days, rel=_pair_rel(pct))
        if hit:
            pool.used.add(hit["id"])
            matched.add(k)
            add([k], [hit], False)
    remaining = [k for k in dates if k not in matched]    # one credit covering several consecutive batches
    i = 0
    while i < len(remaining):
        placed = False
        for length in range(2, MAX_RUN + 1):
            run = remaining[i:i + length]
            if len(run) < length:
                break
            hit = pool.find(sum(sums[k] for k in run), anchors[run[0]], anchors[run[-1]],
                            sum(len(groups[k]) for k in run), amount_tolerance, days, rel=_pair_rel(pct))
            if hit:
                pool.used.add(hit["id"])
                matched.update(run)
                add(run, [hit], False)
                i += length
                placed = True
                break
        if not placed:
            i += 1
    for k in [k for k in dates if k not in matched]:      # one batch paid out as 2-3 separate credits
        split = pool.find_split(sums[k], anchors[k], anchors[k], len(groups[k]), amount_tolerance, days)
        if split:
            pool.used.update(c["id"] for c in split)
            matched.add(k)
            add([k], split, False)
    for k in dates:                                       # the rest: show the closest credit as a near miss
        if k in matched:
            continue
        hit = pool.find(sums[k], anchors[k], anchors[k], len(groups[k]), amount_tolerance, days, near=True)
        if hit:
            pool.used.add(hit["id"])
        add([k], [hit] if hit else [], hit is not None)

    for t in pool.credits:                                # credits nothing explains
        if t["id"] not in pool.used:
            rows.append(_row(t["date"], (t.get("description") or t.get("vendor") or "")[:60], [], [t], [],
                             [_amount_of(t, ignore_sign)], amount_tolerance, pct))
    rows = _sort(rows)
    return {
        "kind": "settlement",
        "title": f"{s_src['name']} batches vs {t_src['name']}",
        "a_source": s_src["name"], "b_source": t_src["name"], "a_id": s_src["id"], "b_id": t_src["id"],
        "key_label": column if is_date else f"{column} (batch)",
        "group_column": column,
        "note": (f"'{s_src['name']}' items are grouped by '{column}' - the column whose group totals best match credits in "
                 f"'{t_src['name']}', found from the data - and each total should equal one credit (a batch may also be paid as "
                 f"2-3 credits, and one credit may cover several consecutive batches). A near miss shows the closest credit. "
                 f"'Only in {t_src['name']}' rows are credits that no batch explains (other customers, transfers, interest)."),
        "summary": _summarise(rows), "rows": rows,
    }


# --------------------------------------------------------------------------
# link 3: what is still outstanding on a booking, paid directly into the bank?
# --------------------------------------------------------------------------

_NAME_STOP = {"imps", "neft", "rtgs", "upi", "from", "payment", "payments", "pvt", "ltd", "inc", "llc", "the", "and", "for",
              "transfer", "fund", "icici", "icic", "hdfc", "axis", "sbin", "razorpay", "paid", "online", "bank", "branch"}


def _name_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{3,}", (text or "").lower()) if w not in _NAME_STOP}


def _residual_link(ref_link: dict, batch_link: dict, ignore_sign: bool, amount_tolerance: float) -> dict | None:
    """Outstanding balances (bookings paid only in part, or not at all) against the bank credits that no batch explains.

    A balance and a credit can pair when their amounts are equal and the credit arrives within ``RESIDUAL_WINDOW_DAYS``
    after the booking. Many credits share round amounts, so the NAMES decide: pairs are scored with a Splink model
    when it is installed (it learns how much a shared name is worth), otherwise by shared name words, and a pair is
    only kept if the names support it.
    """
    from .models import Transaction

    claims = [r for r in ref_link["rows"] if r["status"] in ("a_higher", "only_a") and r["difference"] > 0]
    credit_rows = [r for r in batch_link["rows"] if r["status"] == "only_b" and r["b_items"]]
    if not claims or not credit_rows:
        return None
    claim_txns, credit_txns, claim_by_id, credit_by_id = [], [], {}, {}
    for r in claims:
        first = min((i["date"] for i in r["a_items"] if i["date"]), default="")
        t = Transaction(id=f"claim:{r['key']}", source_id="claims", date=first, amount=r["difference"], vendor=r["label"])
        claim_txns.append(t)
        claim_by_id[t.id] = r
    for r in credit_rows:
        i = r["b_items"][0]
        t = Transaction(id=i["id"], source_id="credits", date=i["date"], amount=abs(i["amount"]) if ignore_sign else i["amount"],
                        vendor=i["note"])
        credit_txns.append(t)
        credit_by_id[t.id] = (r, i)

    pairs: list[tuple[float, Any, Any, dict, str]] = []
    method = "names"
    try:
        from . import probabilistic as P
        raw, _ = P.score_pairs([claim_txns, credit_txns], amount_tolerance, RESIDUAL_WINDOW_DAYS, 0.6)
        for prob, _i, c, _j, k, evidence in raw:
            if c.date and k.date and k.date >= c.date:
                pairs.append((prob, c, k, evidence, "splink"))
        method = "splink"
    except Exception:
        pass
    if method != "splink":
        for c in claim_txns:
            cw = _name_words(c.vendor)
            for k in credit_txns:
                if abs(k.amount - c.amount) <= _tol(amount_tolerance, 1) and k.date >= c.date and \
                        (_ordinal(k.date) or 0) - (_ordinal(c.date) or 0) <= RESIDUAL_WINDOW_DAYS:
                    shared = cw & _name_words(k.vendor)
                    if len(shared) >= 2 or (shared and len(cw) <= 2):
                        pairs.append((min(0.95, 0.6 + 0.15 * len(shared)), c, k, {"name words": len(shared)}, "names"))

    rows, used_claim, used_credit = [], set(), set()
    for prob, c, k, evidence, how in sorted(pairs, key=lambda p: (-p[0], p[1].id, p[2].id)):
        if c.id in used_claim or k.id in used_credit:
            continue
        used_claim.add(c.id)
        used_credit.add(k.id)
        r, i = claim_by_id[c.id], credit_by_id[k.id][1]
        rows.append({
            "key": r["key"], "label": r["label"], "a_count": r["a_count"], "a_total": r["difference"], "b_count": 1,
            "b_total": i["amount"], "difference": round(r["difference"] - i["amount"], 2), "status": "balanced",
            "a_items": r["a_items"], "a_more": r["a_more"], "b_items": [i], "b_more": 0,
            "a_ids": [], "b_ids": [i["id"]],           # the booking's own items stay with the deal row; this row explains the credit
            "probability": round(prob, 3), "evidence": evidence, "method": how,
        })
    if not rows:
        return None
    rows.sort(key=lambda r: -r["probability"])
    return {
        "kind": "residual",
        "title": f"{ref_link['a_source']} outstanding balances paid directly into {batch_link['b_source']}",
        "a_source": ref_link["a_source"], "b_source": batch_link["b_source"],
        "key_label": "Reference / ID",
        "note": (f"What is still outstanding on a '{ref_link['a_source']}' booking after the '{ref_link['b_source']}' payments, "
                 f"matched to credits in '{batch_link['b_source']}' that no batch explains. Same amount, paid after the booking, "
                 f"and the NAME must support it ({'scored by a Splink model that learns from the data' if method == 'splink' else 'shared name words'}). "
                 f"The probability column shows how sure the match is; check the low ones."),
        "summary": _summarise(rows), "rows": rows,
    }


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

def compute_totals(sources: list[dict], txns: list[dict], amount_tolerance: float = 0.01,
                   date_tolerance_days: int = 3, ignore_sign: bool = False,
                   tolerance_pct: float = DEFAULT_TOLERANCE_PCT) -> list[dict]:
    """All aggregate links between the given sources. ``txns`` are stored transaction rows (dicts).

    ``tolerance_pct``: totals that differ by less than this percentage are "close" instead of a mismatch.
    """
    by_source: dict[str, list[dict]] = {s["id"]: [] for s in sources}
    for t in txns:
        if t["source_id"] in by_source:
            by_source[t["source_id"]].append(t)

    links: list[dict] = []
    for i, a in enumerate(sources):
        for b in sources[i + 1:]:
            link = _reference_link(a, by_source[a["id"]], b, by_source[b["id"]], amount_tolerance, ignore_sign, tolerance_pct)
            if link:
                links.append(link)
    linked_by_id = {(l["a_id"], l["b_id"]) for l in links} | {(l["b_id"], l["a_id"]) for l in links}
    for s in sources:
        s_rows = by_source[s["id"]]
        if len(s_rows) < 6:
            continue
        for t in sources:
            if t["id"] == s["id"] or not by_source[t["id"]]:
                continue
            if (s["id"], t["id"]) in linked_by_id:      # already compared by their shared ID: a "batch" there is the same thing
                continue
            link = _batch_link(s, s_rows, t, by_source[t["id"]], amount_tolerance, date_tolerance_days, ignore_sign,
                               tolerance_pct)
            if link:
                links.append(link)

    # chain: A --reference--> processor --batch--> bank. What A is still owed may have been paid straight into the bank.
    for ref in [l for l in links if l["kind"] == "reference"]:
        for batch in [l for l in links if l["kind"] == "settlement"]:
            if batch["a_id"] == ref["b_id"] and batch["b_id"] != ref["a_id"]:
                residual = _residual_link(ref, batch, ignore_sign, amount_tolerance)
                if residual:
                    taken = {r["b_items"][0]["id"] for r in residual["rows"]}
                    batch["rows"] = [r for r in batch["rows"] if not (r["status"] == "only_b" and r["b_items"][0]["id"] in taken)]
                    batch["summary"] = _summarise(batch["rows"])
                    links.append(residual)
    return links


def covered_ids(links: list[dict]) -> dict[str, dict]:
    """Every transaction id a totals row covers -> {link, kind, key, status, ok}. ``ok`` is True when the row is balanced
    or close (the total explains the transaction); False when the row has a difference (the row carries the issue)."""
    out: dict[str, dict] = {}
    for link in links:
        for r in link["rows"]:
            ok = r["status"] in OK_STATUSES
            info = {"link": link["title"], "kind": link["kind"], "key": r["key"], "status": r["status"], "ok": ok}
            for tid in list(r.get("a_ids", [])) + list(r.get("b_ids", [])):
                prev = out.get(tid)
                if prev is None or (ok and not prev["ok"]):
                    out[tid] = info
    return out
