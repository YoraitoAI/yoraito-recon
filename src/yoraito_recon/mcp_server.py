"""MCP server for yoraito-recon."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from yoraito_recon.parser import parse_file, detect_columns, parse_pdf, parse_pdf
from yoraito_recon.matching import run_matching_nway, generate_exceptions_nway
from yoraito_recon.models import Transaction, SourceType
from yoraito_recon.ai import suggest_columns, suggest_matches, explain_exception, detect_anomalies, generate_rules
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
        "match_groups": len(matches),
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
    matches = store.get_match_groups()
    exceptions = store.get_exceptions()
    store.close()
    return json.dumps({
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"], "count": s["record_count"]} for s in sources],
        "match_groups": len(matches),
        "exceptions": len(exceptions),
        "open_exceptions": sum(1 for e in exceptions if e["status"] == "open"),
    }, indent=2)



@mcp.tool()
def recon_suggest_columns(file_path: str) -> str:
    """AI-assisted column detection for unknown file formats.

    Args:
        file_path: Path to the file to analyze

    Returns:
        JSON with auto-detected and AI-suggested column mappings.
    """
    from pathlib import Path
    source, transactions = parse_file(Path(file_path))
    headers = list(transactions[0].raw_data.keys()) if transactions else []
    sample_rows = [t.raw_data for t in transactions[:3]]
    from yoraito_recon.ai import suggest_columns
    suggestion = suggest_columns(headers, sample_rows)
    return json.dumps({
        "headers": headers,
        "auto_detected": detect_columns(headers),
        "ai_suggested": suggestion,
    }, indent=2)


@mcp.tool()
def recon_suggest_matches(exception_id: str) -> str:
    """AI suggests likely matches for an exception.

    Args:
        exception_id: ID of the exception to find matches for

    Returns:
        JSON with suggested matches and reasons.
    """
    store = ReconStore()
    exceptions = store.get_exceptions()
    exc = next((e for e in exceptions if e["id"] == exception_id), None)
    if not exc:
        store.close()
        return json.dumps({"error": "Exception not found"})
    txns = store.get_transactions()
    txn = next((t for t in txns if t["id"] == exc["transaction_id"]), None)
    candidates = [t for t in txns if t["source_id"] != txn["source_id"]] if txn else []
    store.close()
    from yoraito_recon.ai import suggest_matches
    suggestions = suggest_matches(txn or {}, candidates)
    return json.dumps(suggestions, indent=2)


@mcp.tool()
def recon_explain_exception(exception_id: str) -> str:
    """AI explains why a transaction didn't match.

    Args:
        exception_id: ID of the exception to explain

    Returns:
        Plain-English explanation.
    """
    store = ReconStore()
    exceptions = store.get_exceptions()
    exc = next((e for e in exceptions if e["id"] == exception_id), None)
    if not exc:
        store.close()
        return "Exception not found."
    txns = store.get_transactions()
    txn = next((t for t in txns if t["id"] == exc["transaction_id"]), None)
    store.close()
    from yoraito_recon.ai import explain_exception
    return explain_exception(exc, txn or {}, txn.get("source_id", "") if txn else "")


@mcp.tool()
def recon_detect_anomalies() -> str:
    """AI detects unusual patterns in transactions.

    Returns:
        JSON list of anomaly descriptions.
    """
    store = ReconStore()
    txns = store.get_transactions()
    store.close()
    from yoraito_recon.ai import detect_anomalies
    anomalies = detect_anomalies(txns)
    return json.dumps(anomalies, indent=2)


@mcp.tool()
def recon_generate_rules() -> str:
    """AI proposes matching rules from observed successful matches.

    Returns:
        JSON list of proposed rules.
    """
    store = ReconStore()
    matches = store.get_matches()
    txns = store.get_transactions()
    # Build matched pairs
    txn_map = {t["id"]: t for t in txns}
    pairs = []
    for m in matches:
        a = txn_map.get(m["source_a_id"])
        b = txn_map.get(m["source_b_id"])
        if a and b:
            pairs.append({"a": a, "b": b, "match_type": m["match_type"], "confidence": m["confidence"]})
    store.close()
    from yoraito_recon.ai import generate_rules
    rules = generate_rules(pairs)
    return json.dumps(rules, indent=2)




@mcp.tool()
def recon_suggest_columns(file_path: str) -> str:
    """AI-assisted column detection for unknown file formats."""
    from pathlib import Path
    source, transactions = parse_file(Path(file_path))
    headers = list(transactions[0].raw_data.keys()) if transactions else []
    sample_rows = [t.raw_data for t in transactions[:3]]
    suggestion = suggest_columns(headers, sample_rows)
    return json.dumps({
        "headers": headers,
        "auto_detected": detect_columns(headers),
        "ai_suggested": suggestion,
    }, indent=2)


@mcp.tool()
def recon_explain_exception(exception_id: str) -> str:
    """AI explains why a transaction didn't match."""
    store = ReconStore()
    exceptions = store.get_exceptions()
    exc = next((e for e in exceptions if e["id"] == exception_id), None)
    if not exc:
        store.close()
        return "Exception not found."
    txns = store.get_transactions()
    txn = next((t for t in txns if t["id"] == exc["transaction_id"]), None)
    store.close()
    return explain_exception(exc, txn or {}, txn.get("source_id", "") if txn else "")


@mcp.tool()
def recon_detect_anomalies() -> str:
    """AI detects unusual patterns in transactions."""
    store = ReconStore()
    txns = store.get_transactions()
    store.close()
    return json.dumps(detect_anomalies(txns), indent=2)


@mcp.tool()
def recon_generate_rules() -> str:
    """AI proposes matching rules from observed successful matches."""
    store = ReconStore()
    matches = store.get_matches()
    txns = store.get_transactions()
    txn_map = {t["id"]: t for t in txns}
    pairs = []
    for m in matches:
        a = txn_map.get(m["source_a_id"])
        b = txn_map.get(m["source_b_id"])
        if a and b:
            pairs.append({"a": a, "b": b, "match_type": m["match_type"], "confidence": m["confidence"]})
    store.close()
    return json.dumps(generate_rules(pairs), indent=2)



def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
