"""Evidence export for yoraito-recon."""

from __future__ import annotations

import json
import hashlib
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import Exception_, Transaction
from .storage import ReconStore


def generate_evidence_pack(store: ReconStore, output_path: str) -> str:
    """Generate an evidence pack (JSON + ZIP) for audit.

    Returns the path to the generated ZIP file.
    """
    sources = store.get_sources()
    transactions = store.get_transactions()
    matches = store.get_match_groups()
    exceptions = store.get_exceptions()

    # Build evidence data
    evidence = {
        "generated_at": datetime.now().isoformat(),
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

    # Write JSON
    json_path = Path(output_path).with_suffix(".json")
    json_path.write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")

    # Create ZIP with JSON + individual source files
    zip_path = Path(output_path).with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(json_path, "evidence.json")
        # Add a README
        zf.writestr("README.txt", f"Yoraito-Recon Evidence Pack\nGenerated: {evidence['generated_at']}\n"
                                  f"Sources: {len(sources)}\nTransactions: {len(transactions)}\n"
                                  f"Matches: {len(matches)}\nExceptions: {len(exceptions)}\n")

    return str(zip_path)


def generate_report(store: ReconStore) -> str:
    """Generate a text reconciliation report."""
    sources = store.get_sources()
    matches = store.get_match_groups()
    exceptions = store.get_exceptions()
    txns = store.get_transactions()

    lines = []
    lines.append("=" * 60)
    lines.append("RECONCILIATION REPORT")
    lines.append("=" * 60)
    lines.append(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("")

    lines.append("SOURCES")
    lines.append("-" * 40)
    for s in sources:
        lines.append(f"  {s['name']} ({s['type']}): {s['record_count']} records")

    lines.append("")
    lines.append("SUMMARY")
    lines.append("-" * 40)
    lines.append(f"  Total transactions: {len(txns)}")
    lines.append(f"  Total match groups: {len(matches)}")
    lines.append(f"  Total exceptions: {len(exceptions)}")
    lines.append(f"  Open exceptions: {sum(1 for e in exceptions if e['status'] == 'open')}")
    if txns:
        match_rate = len(matches) / max(len(txns), 1) * 100
        lines.append(f"  Match rate: {match_rate:.1f}%")

    lines.append("")
    lines.append("MATCHES")
    lines.append("-" * 40)
    for m in matches:
        members = ', '.join(m.get('members', []) and [mm['transaction_id'] for mm in m['members']] or [])
        lines.append(f"  [{m['match_type']}] {members} (confidence: {m['confidence']:.2f})")

    lines.append("")
    lines.append("EXCEPTIONS")
    lines.append("-" * 40)
    for e in exceptions:
        lines.append(f"  [{e['status']}] {e['type']}: {e['reason']}")
        if e.get("suggested_match_id"):
            lines.append(f"    Suggested: {e['suggested_match_id']} (confidence: {e.get('confidence', 'N/A')})")

    lines.append("")
    lines.append("=" * 60)
    lines.append("END OF REPORT")
    lines.append("=" * 60)

    return "\n".join(lines)
