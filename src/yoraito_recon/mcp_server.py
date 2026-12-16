"""MCP server for yoraito-recon (stdio transport).

Every tool returns a JSON string (or plain text) and reports user errors as
``{"error": "..."}`` instead of raising, so an agent can read and react to them.
All logic lives in ``yoraito_recon.workflow``.
"""

from __future__ import annotations

import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from yoraito_recon import workflow
from yoraito_recon.ai import suggest_columns, suggest_matches, detect_anomalies, generate_rules
from yoraito_recon.evidence import generate_report
from yoraito_recon.parser import detect_columns, parse_file
from yoraito_recon.storage import ReconStore

mcp = MCPServer("yoraito-recon")


def _json(obj) -> str:
    return json.dumps(obj, indent=2, default=str)


def _error(e: Exception) -> str:
    return _json({"error": str(e)})


@mcp.tool()
def recon_ingest(file_path: str, source_type: str = "gl", source_name: str = "") -> str:
    """Import a source file (CSV, Excel .xlsx/.xls or text-based PDF) for reconciliation.

    Args:
        file_path: Path to the file on the machine running this server
        source_type: Type of source: gl, bank, subledger, processor
        source_name: Optional display name for the source

    Returns:
        JSON with source info, the column mapping that was used, and any data-quality warnings.
    """
    try:
        with ReconStore() as store:
            return _json(workflow.ingest_file(store, file_path, source_type, source_name or None))
    except workflow.ReconError as e:
        return _error(e)


@mcp.tool()
def recon_match(amount_tolerance: float = 0.01, date_tolerance: int = 3, vendor_threshold: float = 0.8,
                ignore_sign: bool = False, engine: str = "rules", min_probability: float = 0.7,
                totals_tolerance_pct: float = 0.1) -> str:
    """Run the matching engine across ALL ingested sources (2-way, 3-way, N-way).

    Replaces previous match results. Exceptions already resolved/dismissed keep their state
    if the same transaction is still unmatched.

    Args:
        amount_tolerance: Max absolute amount difference to treat as equal
        date_tolerance: Max days apart to treat dates as equal
        vendor_threshold: Minimum vendor-name similarity (0-1) for fuzzy matches
        ignore_sign: Compare absolute amounts (a ledger credit can match a bank debit)
        engine: "rules" (default) or "probabilistic" (adds a Splink pass; needs the optional dependency)
        min_probability: Match probability required by the probabilistic pass (0-1)
        totals_tolerance_pct: Totals that differ by less than this percent are "close", not a mismatch

    Returns:
        JSON summary: sources, match groups, match rate, unmatched counts, exceptions.
    """
    try:
        with ReconStore() as store:
            r = workflow.run_reconciliation(store, amount_tolerance, date_tolerance, vendor_threshold, ignore_sign,
                                            "", engine, min_probability, totals_tolerance_pct)
    except workflow.ReconError as e:
        return _error(e)
    return _json({
        "summary": r["summary"],
        "sources": r["sources"],
        "unmatched_per_source": {sid: len(v) for sid, v in r["unmatched"].items()},
        "match_types": {t: sum(1 for g in r["match_groups"] if g["type"] == t)
                        for t in sorted({g["type"] for g in r["match_groups"]})},
        "totals": [{"title": l["title"], "summary": l["summary"]} for l in r["totals"]],
    })


@mcp.tool()
def recon_find_duplicates(min_probability: float = 0.85) -> str:
    """Find items that look like the same transaction entered twice within one source (no AI needed).

    Args:
        min_probability: Minimum duplicate probability (0-1)

    Returns:
        JSON: possible duplicate pairs with probability and the method used (splink or rule).
    """
    try:
        with ReconStore() as store:
            return _json(workflow.find_duplicates(store, min_probability))
    except workflow.ReconError as e:
        return _error(e)


@mcp.tool()
def recon_totals(status: str = "attention", limit: int = 50) -> str:
    """Aggregate reconciliation: compare TOTALS instead of single transactions.

    Finds links automatically: items grouped by a shared reference (e.g. payments per booking vs the booking value) and a
    payment processor's items grouped by settlement date vs the bank credits. Use this when one-to-one matching looks poor
    because the data is made of batches or instalments.

    Args:
        status: "attention" (default: differences and missing items), "all", "balanced", "a_higher", "b_higher", "only_a" or "only_b"
        limit: Maximum rows per link

    Returns:
        JSON list of links: title, note, summary counts and totals, and the matching rows (key, per-side count/total, difference, status).
    """
    try:
        with ReconStore() as store:
            links = workflow.get_results(store)["totals"]
    except workflow.ReconError as e:
        return _error(e)
    wanted = {"attention": {"a_higher", "b_higher", "only_a"}}.get(status, None if status == "all" else {status})
    out = []
    for l in links:
        rows = [{k: v for k, v in r.items() if k not in ("a_items", "b_items")} for r in l["rows"]
                if wanted is None or r["status"] in wanted]
        out.append({"title": l["title"], "note": l["note"], "summary": l["summary"], "rows": rows[:max(1, limit)],
                    "rows_total": len(rows)})
    return _json(out)


@mcp.tool()
def recon_history() -> str:
    """List saved reconciliations (every matching run is recorded): name, date, files, match rate, open items.

    Returns:
        JSON list, newest first.
    """
    with ReconStore() as store:
        return _json(workflow.list_history(store))


@mcp.tool()
def recon_export_excel(out_path: str, history_id: str = "") -> str:
    """Write the reconciliation workbook (.xlsx: Summary, Matches, Exceptions, one sheet per source) to a file.
    This WRITES a file on disk; only call it when the user asked for the Excel output.

    Args:
        out_path: Where to save the .xlsx file
        history_id: Export a saved reconciliation from recon_history instead of the current results

    Returns:
        JSON with the written path, or an error.
    """
    try:
        with ReconStore() as store:
            _, data = workflow.build_excel(store, history_id or None)
        from pathlib import Path
        path = Path(out_path)
        path.write_bytes(data)
    except (workflow.ReconError, OSError) as e:
        return _error(e)
    return _json({"written": str(path), "bytes": len(data)})


@mcp.tool()
def recon_exceptions(status: str = "") -> str:
    """List reconciliation exceptions (unmatched items) with transaction details and suggestions.

    Args:
        status: Filter by status: open, resolved, dismissed. Empty for all.

    Returns:
        JSON list of exceptions.
    """
    with ReconStore() as store:
        exceptions = workflow.get_results(store)["exceptions"]
    if status:
        exceptions = [e for e in exceptions if e["status"] == status]
    return _json(exceptions)


@mcp.tool()
def recon_summary() -> str:
    """Get reconciliation summary: sources, counts, match rate, open exceptions.

    Returns:
        JSON summary.
    """
    with ReconStore() as store:
        r = workflow.get_results(store)
    return _json({**r["summary"], "source_count": r["summary"]["sources"], "sources": r["sources"],
                  "totals": [{"title": l["title"], "summary": l["summary"]} for l in r["totals"]]})


@mcp.tool()
def recon_resolve_exception(exception_id: str, status: str = "resolved", resolution: str = "") -> str:
    """Mark an exception resolved or dismissed (or reopen it). This WRITES to the database;
    only call it when the user has decided how the exception should be handled.

    Args:
        exception_id: ID of the exception (from recon_exceptions)
        status: resolved, dismissed or open
        resolution: Note explaining the decision (kept for the audit trail)

    Returns:
        JSON of the updated exception status.
    """
    try:
        with ReconStore() as store:
            exc = workflow.set_exception_status(store, exception_id, status, resolution, resolved_by="mcp-agent")
    except workflow.ReconError as e:
        return _error(e)
    return _json({"id": exc["id"], "status": exc["status"], "resolution": exc["resolution"],
                  "resolved_at": exc["resolved_at"]})


@mcp.tool()
def recon_suggest_columns(file_path: str) -> str:
    """AI-assisted column detection for unknown file formats.

    Args:
        file_path: Path to the file to analyze

    Returns:
        JSON with auto-detected and (if AI is configured) AI-suggested column mappings.
    """
    from pathlib import Path
    try:
        _, transactions = parse_file(Path(file_path))
    except (ValueError, ImportError, OSError) as e:
        return _error(e)
    headers = list(transactions[0].raw_data.keys()) if transactions else []
    return _json({
        "headers": headers,
        "auto_detected": detect_columns(headers),
        "ai_suggested": suggest_columns(headers, [t.raw_data for t in transactions[:3]]),
    })


@mcp.tool()
def recon_suggest_matches(exception_id: str) -> str:
    """AI suggests likely matches for an exception (requires an AI provider).

    Args:
        exception_id: ID of the exception to find matches for

    Returns:
        JSON list of suggested matches with likelihood and reason ([] if AI is not configured).
    """
    with ReconStore() as store:
        exc = store.get_exception(exception_id)
        if exc is None:
            return _json({"error": "Exception not found"})
        txns = store.get_transactions()
        matched = {m["transaction_id"] for g in store.get_match_groups() for m in g["members"]}
    txn = next((t for t in txns if t["id"] == exc["transaction_id"]), {})
    candidates = [t for t in txns if t["source_id"] != exc["source_id"] and t["id"] not in matched]
    return _json(suggest_matches(txn, candidates))


@mcp.tool()
def recon_explain_exception(exception_id: str) -> str:
    """Explain in plain English why a transaction didn't match (AI if configured, else a basic note).

    Args:
        exception_id: ID of the exception to explain

    Returns:
        Plain-English explanation.
    """
    try:
        with ReconStore() as store:
            return workflow.explain(store, exception_id)["explanation"]
    except workflow.ReconError as e:
        return str(e)


@mcp.tool()
def recon_detect_anomalies() -> str:
    """AI detects unusual patterns (duplicates, outliers, round numbers) in ingested transactions.

    Returns:
        JSON list of anomaly descriptions ([] if AI is not configured).
    """
    with ReconStore() as store:
        txns = store.get_transactions()
    return _json(detect_anomalies(txns))


@mcp.tool()
def recon_generate_rules() -> str:
    """AI proposes matching rules from the groups matched so far (requires an AI provider).

    Returns:
        JSON list of proposed rules ([] if AI is not configured or nothing is matched yet).
    """
    with ReconStore() as store:
        groups = workflow.matched_groups_for_rules(store)
    return _json(generate_rules(groups))


@mcp.tool()
def recon_checks(history_id: str = "") -> str:
    """Run the reliability checks (deterministic, no AI) on the current results or a saved run.

    Checks: results up to date, matched groups balance, files cover the same dates, share of open items, low-confidence
    matches, material open items, ageing, per-file coverage, plus the input checks made at run time. A *critical*
    failure closes the sign-off gate.

    Args:
        history_id: Optional ID of a saved reconciliation (from recon_history); empty = the current results

    Returns:
        JSON with pass/warn/fail counts, ``gate_open`` and every check with its evidence.
    """
    try:
        with ReconStore() as store:
            return _json(workflow.get_checks(store, history_id or None))
    except workflow.ReconError as e:
        return _error(e)


@mcp.tool()
def recon_dashboard() -> str:
    """Dashboard numbers for the current reconciliation: reconciled rate, open items and their value, coverage per file,
    ageing, checks, sign-off status, the trend across saved runs and recent activity.

    Returns:
        JSON dashboard.
    """
    from yoraito_recon.dashboard import build_dashboard
    with ReconStore() as store:
        return _json(build_dashboard(store))


@mcp.tool()
def recon_queries(history_id: str = "") -> str:
    """Draft clarification requests: every open item turned into a question for the owner of its file, with a priority
    and a ready-to-send message per file. Read-only; nothing is sent anywhere.

    Args:
        history_id: Optional ID of a saved reconciliation; empty = the current results

    Returns:
        JSON groups (one per file) with items, subject and message body.
    """
    try:
        with ReconStore() as store:
            return _json(workflow.get_queries(store, history_id or None))
    except workflow.ReconError as e:
        return _error(e)


@mcp.tool()
def recon_signoff_status(history_id: str = "") -> str:
    """Review status of a reconciliation: pending / submitted / approved / rejected, who prepared and approved it,
    the checks gate and what a person may do next. Read-only.

    Args:
        history_id: Optional ID of a saved reconciliation; empty = the current results

    Returns:
        JSON sign-off view.
    """
    from yoraito_recon import signoff
    try:
        with ReconStore() as store:
            return _json(signoff.get_signoff(store, history_id or None))
    except workflow.ReconError as e:
        return _error(e)


@mcp.tool()
def recon_submit_for_review(comment: str = "", history_id: str = "") -> str:
    """Hand a reconciliation to a human reviewer (status becomes 'submitted'). This WRITES to the database and the
    audit trail, recorded as 'mcp-agent'. Approving or rejecting is deliberately NOT available to agents: that is a
    human decision.

    Args:
        comment: Optional note for the reviewer
        history_id: Optional ID of a saved reconciliation; empty = the current results

    Returns:
        JSON sign-off view after the change.
    """
    from yoraito_recon import signoff
    try:
        with ReconStore() as store:
            return _json(signoff.act(store, "submit", "mcp-agent", comment, history_id or None))
    except workflow.ReconError as e:
        return _error(e)


@mcp.tool()
def recon_report() -> str:
    """Generate the plain-text reconciliation report (sources, summary, matches, exceptions).

    Returns:
        The report text.
    """
    with ReconStore() as store:
        return generate_report(store)


def register(target, context) -> None:
    """yoraito-mcp pack: the same reconciliation tools on the shared server, audited there."""
    from importlib import resources
    for tool in mcp._tool_manager.list_tools():
        target.tool(name=tool.name, description=tool.description)(tool.fn)
    skill = Path(__file__).resolve().parents[2] / "skills" / "yoraito-recon.md"
    target.skill(skill if skill.is_file() else resources.files("yoraito_recon") / "skills" / "yoraito-recon.md")


def serve_stdio(server) -> None:
    """Run the server over explicit stdin/stdout streams.

    The SDK's default stdio transport diverts file descriptors 0 and 1. A
    PyInstaller one-file launcher re-executes itself, and that diversion can
    leave the first response buffered until stdin closes. Explicit streams
    skip the diversion and work in a normal process and a frozen one.
    """
    import sys

    import anyio
    from mcp.server.stdio import stdio_server

    async def run() -> None:
        async with stdio_server(
            stdin=anyio.wrap_file(sys.stdin),
            stdout=anyio.wrap_file(sys.stdout),
        ) as (read_stream, write_stream):
            await server._lowlevel_server.run(
                read_stream,
                write_stream,
                server._lowlevel_server.create_initialization_options(),
            )

    anyio.run(run)


def main():
    serve_stdio(mcp)


if __name__ == "__main__":
    main()
