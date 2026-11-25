"""Evidence export for yoraito-recon."""

from __future__ import annotations

import json
import hashlib
import zipfile
from datetime import datetime
from pathlib import Path

from .storage import ReconStore
from .workflow import get_results


def generate_evidence_pack(store: ReconStore, output_path: str) -> str:
    """Generate an evidence pack (JSON + ZIP) for audit.

    Writes ``<output_path>.json`` and ``<output_path>.zip`` and returns the ZIP path.
    """
    sources = store.get_sources()
    transactions = store.get_transactions()
    matches = store.get_match_groups()
    exceptions = store.get_exceptions()
    last_run = store.get_last_run()

    evidence = {
        "generated_at": datetime.now().isoformat(),
        "last_run": last_run,
        "sources": sources,
        "transactions": transactions,
        "matches": matches,
        "exceptions": exceptions,
        "summary": {
            "total_sources": len(sources),
            "total_transactions": len(transactions),
            "total_matches": len(matches),
            "total_exceptions": len(exceptions),
            "open_exceptions": sum(1 for e in exceptions if e["status"] == "open"),
        },
        "integrity": {
            "transaction_count": len(transactions),
            "match_count": len(matches),
            "hash": hashlib.sha256(json.dumps(transactions, sort_keys=True, default=str).encode()).hexdigest(),
        },
    }

    # who reviewed it, what the checks said, and everything that was done (review/audit evidence)
    from . import signoff
    from .reliability import run_battery
    hid = signoff.live_history_id(store)
    evidence["review"] = {
        "checks": run_battery(get_results(store)),
        "signoff": signoff.get_signoff(store, hid) if hid else None,
        "audit_trail": store.get_audit(hid, 5000) if hid else [],
    }

    json_path = Path(output_path).with_suffix(".json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")

    zip_path = Path(output_path).with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(json_path, "evidence.json")
        zf.writestr("report.txt", generate_report(store))
        zf.writestr("README.txt", f"Yoraito-Recon Evidence Pack\nGenerated: {evidence['generated_at']}\n"
                                  f"Sources: {len(sources)}\nTransactions: {len(transactions)}\n"
                                  f"Matches: {len(matches)}\nExceptions: {len(exceptions)}\n"
                                  f"Transactions SHA-256: {evidence['integrity']['hash']}\n")

    return str(zip_path)


def _fmt(t: dict) -> str:
    amount = f"{t['amount']:,.2f}" if t.get("amount") is not None else "?"
    ref = f" {t['reference']}" if t.get("reference") else ""
    return f"{t.get('source_name')}: {t.get('date') or '?'} {amount}{ref} {t.get('vendor') or ''}".rstrip()


def generate_report(store: ReconStore) -> str:
    """Generate a text reconciliation report."""
    r = get_results(store)
    s = r["summary"]

    lines = []
    lines.append("=" * 60)
    lines.append("RECONCILIATION REPORT")
    lines.append("=" * 60)
    lines.append(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    if s["has_run"]:
        lines.append(f"Matching run: {s['ran_at']}  params: {s['params']}")
        if s["stale"]:
            lines.append("WARNING: sources changed since the last matching run; re-run matching.")
    else:
        lines.append("Matching has not been run yet.")
    lines.append("")

    lines.append("SOURCES")
    lines.append("-" * 40)
    for src in r["sources"]:
        lines.append(f"  {src['name']} ({src['type']}): {src['record_count']} records")

    lines.append("")
    lines.append("SUMMARY")
    lines.append("-" * 40)
    lines.append(f"  Total transactions: {s['total_transactions']}")
    lines.append(f"  Match groups: {s['match_groups']}")
    lines.append(f"  Matched transactions: {s['matched_transactions']}")
    lines.append(f"  Unmatched transactions: {s['unmatched_transactions']}")
    lines.append(f"  Exceptions: {s['exceptions']} (open: {s['open_exceptions']})")
    if s["has_run"] and s["total_transactions"]:
        lines.append(f"  Match rate: {s['match_rate']:.1f}%")

    lines.append("")
    lines.append("MATCHES")
    lines.append("-" * 40)
    for g in r["match_groups"]:
        lines.append(f"  [{g['type']}] confidence {g['confidence']:.2f}")
        for m in g["members"]:
            lines.append(f"      {_fmt(m)}")

    lines.append("")
    lines.append("EXCEPTIONS")
    lines.append("-" * 40)
    for e in r["exceptions"]:
        lines.append(f"  [{e['status']}] {e['type']}: {e['reason']}")
        lines.append(f"      Item: {_fmt(e['transaction'])}")
        for sug in e["suggested"]:
            conf = f"{e['confidence']:.2f}" if e["confidence"] is not None else "N/A"
            lines.append(f"      Suggested: {_fmt(sug)} (confidence: {conf})")
        if e["resolution"]:
            lines.append(f"      Resolution ({e['resolved_by']}): {e['resolution']}")

    lines.append("")
    lines.append("=" * 60)
    lines.append("END OF REPORT")
    lines.append("=" * 60)

    return "\n".join(lines)
