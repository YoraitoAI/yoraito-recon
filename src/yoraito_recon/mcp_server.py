"""MCP server for yoraito-recon."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from yoraito_recon.parser import parse_file, detect_columns
from yoraito_recon.matching import run_matching, generate_exceptions
from yoraito_recon.models import Transaction, SourceType
from yoraito_recon.storage import ReconStore

mcp = MCPServer("yoraito-recon")


@mcp.tool()
def recon_ingest(file_path: str, source_type: str = "gl", source_name: str = "") -> str:
    """Import a source file (CSV or Excel) for reconciliation.

    Args:
        file_path: Path to the CSV or Excel file
        source_type: Type of source: gl, bank, subledger, processor
        source_name: Optional display name for the source

    Returns:
        JSON with source info and detected columns.
    """
    from pathlib import Path
    source, transactions = parse_file(Path(file_path), SourceType(source_type))
    if source_name:
        source.name = source_name
    store = ReconStore()
    store.save_source(source)
    store.save_transactions(transactions)
    store.close()
    return json.dumps({
        "source_id": source.id,
        "source_name": source.name,
        "source_type": source.type.value,
        "record_count": len(transactions),
        "columns": detect_columns(list(transactions[0].raw_data.keys()) if transactions else []),
    }, indent=2)


@mcp.tool()
def recon_match(amount_tolerance: float = 0.01, date_tolerance: int = 3, vendor_threshold: float = 0.8) -> str:
    """Run the matching engine across all ingested sources.

    Returns:
        JSON with match results, unmatched items, and exceptions.
    """
    store = ReconStore()
    sources = store.get_sources()
    if len(sources) < 2:
        return json.dumps({"error": "Need at least 2 sources. Ingest two files first."})

    src_a, src_b = sources[0], sources[1]
    txns_a_raw = store.get_transactions(src_a["id"])
    txns_b_raw = store.get_transactions(src_b["id"])

    txns_a = [Transaction(**{k: v for k, v in t.items() if k in Transaction.__dataclass_fields__}) for t in txns_a_raw]
    txns_b = [Transaction(**{k: v for k, v in t.items() if k in Transaction.__dataclass_fields__}) for t in txns_b_raw]

    matches, unmatched_a, unmatched_b = run_matching(txns_a, txns_b, amount_tolerance, date_tolerance, vendor_threshold)
    exceptions = generate_exceptions(txns_a, txns_b, unmatched_a, unmatched_b, matches)

    store.save_matches(matches)
    store.save_exceptions(exceptions)
    store.close()

    return json.dumps({
        "source_a": {"name": src_a["name"], "count": len(txns_a)},
        "source_b": {"name": src_b["name"], "count": len(txns_b)},
        "matches": len(matches),
        "unmatched_a": len(unmatched_a),
        "unmatched_b": len(unmatched_b),
        "exceptions": len(exceptions),
        "match_rate": round(len(matches) / max(len(txns_a), len(txns_b)) * 100, 1) if txns_a and txns_b else 0,
    }, indent=2)


@mcp.tool()
def recon_exceptions(status: str = "") -> str:
    """List reconciliation exceptions.

    Args:
        status: Filter by status: open, resolved, dismissed. Empty for all.

    Returns:
        JSON list of exceptions.
    """
    store = ReconStore()
    exceptions = store.get_exceptions(status or None)
    store.close()
    return json.dumps(exceptions, indent=2, default=str)


@mcp.tool()
def recon_summary() -> str:
    """Get reconciliation summary.

    Returns:
        JSON with sources, match counts, and exception counts.
    """
    store = ReconStore()
    sources = store.get_sources()
    matches = store.get_matches()
    exceptions = store.get_exceptions()
    store.close()
    return json.dumps({
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"], "count": s["record_count"]} for s in sources],
        "matches": len(matches),
        "exceptions": len(exceptions),
        "open_exceptions": sum(1 for e in exceptions if e["status"] == "open"),
    }, indent=2)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
