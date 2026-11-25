"""Dashboard: the numbers a controller wants on one screen.

KPIs for the current reconciliation, per-file coverage, how old the open items are, what kinds of problems they are,
the reliability checks, the sign-off state, the trend across saved runs and the latest activity. All of it is derived from
data the engine already produced - nothing here is estimated.
"""

from __future__ import annotations

from . import signoff
from .reliability import aging_buckets, materiality, open_items, run_battery, source_stats
from .storage import ReconStore

TREND_RUNS = 24
RECENT_RUNS = 8
ACTIVITY = 10


def _trend(store: ReconStore) -> list[dict]:
    """Saved runs, oldest first, with the rate that matters (reconciled, falling back to match rate for old runs)."""
    signoffs = store.list_signoffs()
    out = []
    for h in store.list_history():
        s = h.get("summary") or {}
        rate = s.get("reconciled_rate") if s.get("reconciled_rate") is not None else s.get("match_rate", 0.0)
        out.append({"id": h["id"], "name": h["name"], "at": h.get("updated_at") or h["created_at"],
                    "rate": rate, "open": s.get("open_exceptions", 0), "transactions": s.get("total_transactions", 0),
                    "signoff": (signoffs.get(h["id"]) or {}).get("status", "pending")})
    out.sort(key=lambda r: r["at"])
    return out


def build_dashboard(store: ReconStore) -> dict:
    from .workflow import get_results
    results = get_results(store)
    s = results["summary"]
    trend = _trend(store)
    activity = store.get_audit(limit=ACTIVITY)
    if not s["has_run"]:
        return {"has_run": False, "sources": len(results["sources"]), "trend": trend[-TREND_RUNS:],
                "recent_runs": list(reversed(trend))[:RECENT_RUNS], "activity": activity}
    opened = open_items(results)
    by_type: dict[str, dict] = {}
    for e in opened:
        b = by_type.setdefault(e["type"], {"type": e["type"], "count": 0, "amount": 0.0})
        b["count"] += 1
        b["amount"] = round(b["amount"] + abs(float(e["transaction"].get("amount") or 0)), 2)
    battery = run_battery(results)
    hid = signoff.live_history_id(store)
    rec = store.get_signoff(hid) if hid else None
    return {
        "has_run": True,
        "ran_at": s["ran_at"], "stale": s["stale"], "history_id": hid,
        "kpis": {
            "reconciled_rate": s.get("reconciled_rate", s["match_rate"]),
            "transactions": s["total_transactions"],
            "with_counterpart": s.get("with_counterpart", s["matched_transactions"]),
            "fully_reconciled": s.get("fully_reconciled", s["matched_transactions"]),
            "open_items": len(opened),
            "open_amount": round(sum(abs(float(e["transaction"].get("amount") or 0)) for e in opened), 2),
            "differences": s.get("differences", 0),
            "low_confidence": s.get("low_confidence_groups", 0),
            "match_groups": s["match_groups"],
            "materiality": materiality(results),
        },
        "by_source": source_stats(results),
        "aging": aging_buckets(results),
        "open_by_type": sorted(by_type.values(), key=lambda b: -b["count"]),
        "groups_by_type": s.get("groups_by_type", {}),
        "checks": {k: battery[k] for k in ("total", "pass", "warn", "fail", "critical", "gate_open", "blockers")},
        "signoff": {"status": (rec or {}).get("status", "pending"), "prepared_by": (rec or {}).get("prepared_by"),
                    "reviewed_by": (rec or {}).get("reviewed_by")},
        "trend": trend[-TREND_RUNS:],
        "recent_runs": list(reversed(trend))[:RECENT_RUNS],
        "activity": activity,
    }
