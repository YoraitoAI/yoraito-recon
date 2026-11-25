"""Reliability checks: a deterministic validation battery for a finished reconciliation.

"The engine computes, the checks make sure the result is internally consistent and sane before anyone signs off."
Every check returns a row with a status (``pass`` / ``warn`` / ``fail``), a severity (``info`` / ``warning`` /
``critical``), a plain-language detail and the values behind it, so a reviewer sees exactly what passed or failed and why.
A *critical* failure closes the sign-off gate (see ``signoff.py``).

This module is a pure function of the dict that ``workflow.get_results`` returns (the same shape that is saved with
every history entry), so it works identically for the live run, for a saved run, and in tests. It never calls an AI.

Checks
------
* **fresh**            - the results still match the files and settings (critical when stale).
* **group_balance**    - every matched group nets to ~zero across its sources (critical when one does not).
* **period_overlap**   - the files cover overlapping dates (critical when two files share no dates at all).
* **open_ratio**       - share of in-scope items still open: <10% pass, 10-30% warn, >30% fail (critical).
* **low_confidence**   - matches with no ID or name supporting them (50% confidence).
* **materiality**      - open items large enough to matter (>= 5% of the largest file's gross value).
* **aging**            - open items by age; warns on anything older than 60 days.
* **source_coverage**  - a file where fewer than half the rows have a counterpart (wrong file or period?).
* **input:*** - the per-file checks made at run time (statement running-balance tie-out, duplicate rows).
"""

from __future__ import annotations

from datetime import date, datetime

MATERIALITY_PCT = 5.0                      # of the largest source's gross value
OPEN_WARN, OPEN_FAIL = 0.10, 0.30          # share of in-scope items still open
LOW_CONFIDENCE = 0.6
AGE_BUCKETS = (("0-30 days", 0, 30), ("31-60 days", 31, 60), ("61-90 days", 61, 90), ("90+ days", 91, 10 ** 9))


def parse_date(value) -> date | None:
    """First 10 characters of an ISO date/time string, else None."""
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def reference_date(results: dict) -> date:
    """Ages are measured from the day the run was made, so a saved run always ages the same way."""
    return parse_date((results.get("summary") or {}).get("ran_at")) or date.today()


def _amt(t: dict) -> float:
    try:
        return float(t.get("amount") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _row(check_id: str, name: str, status: str, severity: str, detail: str, values: dict | None = None) -> dict:
    return {"id": check_id, "check": name, "status": status, "severity": severity, "detail": detail,
            "values": values or {}}


# -- building blocks (shared with the dashboard and the queries) ------------------------------------------------

def open_items(results: dict) -> list[dict]:
    """Exceptions still open (no counterpart anywhere), each with its transaction view."""
    return [e for e in results.get("exceptions") or [] if e.get("status") == "open"]


def source_stats(results: dict) -> list[dict]:
    """Per file: size, value, how much has a counterpart, how much is open, and the dates it covers."""
    matched: dict[str, list[dict]] = {}
    for g in results.get("match_groups") or []:
        for m in g["members"]:
            matched.setdefault(m["source_id"], []).append(m)
    exc_by_source: dict[str, list[dict]] = {}
    for e in results.get("exceptions") or []:
        exc_by_source.setdefault(e["transaction"].get("source_id"), []).append(e)
    out = []
    for s in results.get("sources") or []:
        sid = s["id"]
        mt = matched.get(sid, [])
        um = (results.get("unmatched") or {}).get(sid, [])
        oos = (results.get("out_of_scope") or {}).get(sid, [])
        exc = exc_by_source.get(sid, [])
        open_ = [e for e in exc if e["status"] == "open"]
        in_scope = len(mt) + len(um)
        in_totals = max(0, len(um) - len(exc))             # unmatched one-to-one, but explained by a total
        dates = [d for d in (parse_date(t.get("date")) for t in mt + um + oos) if d]
        out.append({
            "id": sid, "name": s["name"], "type": s["type"], "records": s["record_count"], "in_scope": in_scope,
            "out_of_scope": len(oos),
            "gross": round(sum(abs(_amt(t)) for t in mt + um), 2), "net": round(sum(_amt(t) for t in mt + um), 2),
            "matched": len(mt), "matched_amount": round(sum(abs(_amt(t)) for t in mt), 2),
            "explained_by_totals": in_totals,
            "open": len(open_), "open_amount": round(sum(abs(_amt(e["transaction"])) for e in open_), 2),
            "counterpart_rate": round((len(mt) + in_totals) / in_scope * 100, 1) if in_scope else 0.0,
            "date_from": min(dates).isoformat() if dates else None, "date_to": max(dates).isoformat() if dates else None,
        })
    return out


def aging_buckets(results: dict, ref: date | None = None) -> list[dict]:
    """Open items by age of the transaction (days before the run date). Undated items get their own bucket."""
    ref = ref or reference_date(results)
    buckets = [{"label": label, "count": 0, "amount": 0.0, "_lo": lo, "_hi": hi} for label, lo, hi in AGE_BUCKETS]
    undated = {"label": "undated", "count": 0, "amount": 0.0}
    for e in open_items(results):
        t = e["transaction"]
        d = parse_date(t.get("date"))
        target = undated if d is None else next(b for b in buckets if b["_lo"] <= max(0, (ref - d).days) <= b["_hi"])
        target["count"] += 1
        target["amount"] = round(target["amount"] + abs(_amt(t)), 2)
    out = [{k: v for k, v in b.items() if not k.startswith("_")} for b in buckets]
    return out + ([undated] if undated["count"] else [])


def materiality(results: dict) -> float:
    gross = [s["gross"] for s in source_stats(results)]
    return round(max(gross or [0.0]) * MATERIALITY_PCT / 100, 2)


def _group_difference(group: dict, ignore_sign: bool) -> float:
    sums: dict[str, float] = {}
    for m in group["members"]:
        v = _amt(m)
        sums[m["source_id"]] = sums.get(m["source_id"], 0.0) + (abs(v) if ignore_sign else v)
    vals = list(sums.values())
    return round(max(vals) - min(vals), 2) if len(vals) > 1 else 0.0


# -- the checks -------------------------------------------------------------------------------------------------

def _check_fresh(results: dict) -> dict:
    if (results.get("summary") or {}).get("stale"):
        return _row("fresh", "Freshness of the results", "fail", "critical",
                    "The files or settings changed since the last run, so these results no longer describe them. "
                    "Run matching again.")
    return _row("fresh", "Freshness of the results", "pass", "info", "The results match the current files and settings.")


def _check_group_balance(results: dict) -> dict:
    params = (results.get("summary") or {}).get("params") or {}
    tol, ignore_sign = float(params.get("amount_tolerance") or 0.0), bool(params.get("ignore_sign"))
    bad = []
    for i, g in enumerate(results.get("match_groups") or []):
        allowed = tol * max(1, len(g["members"])) + 1e-6          # several items each within tolerance add up
        diff = _group_difference(g, ignore_sign)
        if abs(diff) > allowed:
            bad.append({"group": f"G{i + 1:03d}", "type": g["type"], "difference": diff})
    n = len(results.get("match_groups") or [])
    if bad:
        worst = max(bad, key=lambda b: abs(b["difference"]))
        return _row("group_balance", "Balance of matched groups", "fail", "critical",
                    f"{len(bad)} of {n} matched group(s) do not net to zero across their files "
                    f"(worst: {worst['group']}, difference {worst['difference']:,.2f}).", {"groups": bad[:20]})
    return _row("group_balance", "Balance of matched groups", "pass", "info",
                f"All {n} matched group(s) net to zero across their files (within the amount tolerance).",
                {"groups": n})


def _check_period_overlap(stats: list[dict]) -> dict:
    spans = [(s["name"], parse_date(s["date_from"]), parse_date(s["date_to"])) for s in stats]
    spans = [x for x in spans if x[1] and x[2]]
    if len(spans) < 2:
        return _row("period_overlap", "Date overlap between files", "pass", "info", "Not enough dated rows to compare periods.")
    start, end = max(s[1] for s in spans), min(s[2] for s in spans)
    ranges = {name: f"{a.isoformat()} to {b.isoformat()}" for name, a, b in spans}
    if start > end:
        return _row("period_overlap", "Date overlap between files", "fail", "critical",
                    "Two or more files share no dates at all (" + "; ".join(f"{n}: {r}" for n, r in ranges.items()) +
                    "). They cannot reconcile: wrong file or wrong period?", {"ranges": ranges})
    return _row("period_overlap", "Date overlap between files", "pass", "info",
                f"The files overlap from {start.isoformat()} to {end.isoformat()}.", {"ranges": ranges})


def _check_open_ratio(results: dict, stats: list[dict]) -> dict:
    s = results.get("summary") or {}
    total = sum(x["in_scope"] for x in stats) or int(s.get("total_transactions") or 0)
    opened = len(open_items(results))
    ratio = opened / total if total else 0.0
    status, severity = (("pass", "info") if ratio < OPEN_WARN else ("warn", "warning") if ratio < OPEN_FAIL
                        else ("fail", "critical"))
    amount = round(sum(abs(_amt(e["transaction"])) for e in open_items(results)), 2)
    detail = f"{ratio:.0%} of the items compared are still open (value {amount:,.2f})."
    if status != "pass":
        detail += (f" Resolve or dismiss them (each with a note), or check you have the right files and settings. "
                   f"Below {OPEN_WARN:.0%} is healthy; above {OPEN_FAIL:.0%} blocks approval until reviewed.")
    return _row("open_ratio", f"Open items ({opened:,} of {total:,})", status, severity, detail,
                {"open": opened, "total": total, "ratio": round(ratio, 4), "open_amount": amount})


def _check_low_confidence(results: dict) -> dict:
    low = [g for g in results.get("match_groups") or [] if g["confidence"] < LOW_CONFIDENCE]
    if low:
        return _row("low_confidence", "Evidence behind matches", "warn", "warning",
                    f"{len(low)} match(es) are low confidence: the amounts and dates fit but no shared ID or name "
                    "supports them. Check them in the Matched tab.", {"count": len(low)})
    return _row("low_confidence", "Evidence behind matches", "pass", "info",
                "Every match is backed by a reference, a name or a settlement batch.")


def _check_materiality(results: dict) -> dict:
    limit = materiality(results)
    big = sorted((e for e in open_items(results) if limit and abs(_amt(e["transaction"])) >= limit),
                 key=lambda e: -abs(_amt(e["transaction"])))
    if big:
        top = [{"id": e["id"], "source": e["transaction"].get("source_name"), "date": e["transaction"].get("date"),
                "amount": _amt(e["transaction"])} for e in big[:5]]
        return _row("materiality", "Material open items", "warn", "warning",
                    f"{len(big)} open item(s) are at least {MATERIALITY_PCT:g}% of the largest file's value "
                    f"({limit:,.2f}); the largest is {top[0]['amount']:,.2f}.", {"threshold": limit, "items": top})
    return _row("materiality", "Material open items", "pass", "info",
                f"No open item reaches the materiality threshold ({limit:,.2f}).", {"threshold": limit})


def _check_aging(results: dict) -> dict:
    buckets = aging_buckets(results)
    old = sum(b["count"] for b in buckets if b["label"] in ("61-90 days", "90+ days"))
    detail = ", ".join(f"{b['label']}: {b['count']}" for b in buckets if b["count"]) or "no open items"
    if old:
        return _row("aging", "Age of open items", "warn", "warning",
                    f"{old} open item(s) are older than 60 days ({detail}). Old items are the ones auditors ask about.",
                    {"buckets": buckets})
    return _row("aging", "Age of open items", "pass", "info", f"No open item is older than 60 days ({detail}).",
                {"buckets": buckets})


def _check_source_coverage(stats: list[dict]) -> dict:
    low = [s for s in stats if s["in_scope"] and s["counterpart_rate"] < 50.0]
    if low:
        return _row("source_coverage", "Match coverage per file", "warn", "warning",
                    "; ".join(f"'{s['name']}': only {s['counterpart_rate']:g}% of its rows have a counterpart" for s in low)
                    + ". A file this poorly matched is often the wrong file or period.",
                    {"sources": [{"name": s["name"], "rate": s["counterpart_rate"]} for s in low]})
    return _row("source_coverage", "Match coverage per file", "pass", "info",
                "At least half the rows of every file have a counterpart.")


def run_battery(results: dict) -> dict:
    """Run every check on a ``get_results`` dict -> counts, the gate flag and the check rows."""
    summary = results.get("summary") or {}
    if not summary.get("has_run"):
        return {"has_run": False, "total": 0, "pass": 0, "warn": 0, "fail": 0, "critical": 0, "gate_open": False,
                "blockers": ["Run matching first."], "checks": []}
    stats = source_stats(results)
    checks = [_check_fresh(results), _check_group_balance(results), _check_period_overlap(stats),
              _check_open_ratio(results, stats), _check_low_confidence(results), _check_materiality(results),
              _check_aging(results), _check_source_coverage(stats)]
    for i, c in enumerate(summary.get("checks") or []):         # the per-file input checks made at run time
        ok = c.get("status") == "ok"
        checks.append(_row(f"input:{i}", c.get("check", "Input check"), "pass" if ok else "warn",
                           "info" if ok else "warning", c.get("detail", "")))
    blockers = [c for c in checks if c["severity"] == "critical" and c["status"] == "fail"]
    return {
        "has_run": True, "total": len(checks),
        "pass": sum(c["status"] == "pass" for c in checks), "warn": sum(c["status"] == "warn" for c in checks),
        "fail": sum(c["status"] == "fail" for c in checks), "critical": len(blockers),
        "gate_open": not blockers, "blockers": [f"{c['check']}: {c['detail']}" for c in blockers], "checks": checks,
    }
