"""Shared reconciliation workflow used by the CLI, the web app and the MCP server.

Keeping ingest -> match -> results in one place means the three interfaces cannot
drift apart (they previously each re-implemented it, and drifted).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from .matching import (
    DEFAULT_AMOUNT_TOLERANCE, DEFAULT_DATE_TOLERANCE_DAYS, DEFAULT_VENDOR_SIMILARITY,
    generate_exceptions_nway, run_matching_nway,
)
from .models import ExceptionStatus, SourceType, Transaction
from .parser import parse_file
from .storage import ReconStore


class ReconError(ValueError):
    """A user-correctable problem (bad input, not enough sources, unknown id)."""


# -- ingest ---------------------------------------------------------------

def ingest_file(store: ReconStore, path: str | Path, source_type: str = "gl",
                source_name: str | None = None,
                column_mapping: dict[str, str] | None = None) -> dict:
    """Parse a file and save it as a source. Returns a JSON-friendly summary."""
    try:
        st = SourceType(source_type)
    except ValueError:
        raise ReconError(f"Unknown source type {source_type!r}. Use one of: "
                         + ", ".join(t.value for t in SourceType))
    path = Path(path)
    if not path.exists():
        raise ReconError(f"File not found: {path}")
    try:
        source, transactions = parse_file(path, st, column_mapping)
    except (ValueError, ImportError) as e:
        raise ReconError(str(e)) from e
    if source_name:
        source.name = source_name

    already = any(s["id"] == source.id for s in store.get_sources())
    store.save_source(source)
    store.save_transactions(transactions)
    return {
        "source_id": source.id,
        "source_name": source.name,
        "source_type": source.type.value,
        "record_count": len(transactions),
        "columns": source.column_mapping,
        "warnings": source.warnings,
        "already_imported": already,
    }


# -- matching -------------------------------------------------------------

def _to_transactions(rows: list[dict]) -> list[Transaction]:
    fields = Transaction.__dataclass_fields__
    return [Transaction(**{k: v for k, v in r.items() if k in fields}) for r in rows]


def _signature(sources: list[dict]) -> str:
    return "|".join(f"{s['id']}:{s['record_count']}" for s in sorted(sources, key=lambda s: s["id"]))


def run_reconciliation(store: ReconStore,
                       amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
                       date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
                       vendor_threshold: float = DEFAULT_VENDOR_SIMILARITY) -> dict:
    """Match across every ingested source and replace the stored results.

    Exceptions a user already resolved/dismissed keep that state if the same transaction is
    still unmatched after the re-run. Returns ``get_results(store)``.
    """
    if amount_tolerance < 0 or date_tolerance_days < 0 or not 0 <= vendor_threshold <= 1:
        raise ReconError("Tolerances must be >= 0 and the vendor threshold must be between 0 and 1.")
    sources = store.get_sources()
    if len(sources) < 2:
        raise ReconError("Need at least 2 sources. Ingest two files first.")

    all_txns = [_to_transactions(store.get_transactions(s["id"])) for s in sources]
    groups, unmatched = run_matching_nway(all_txns, amount_tolerance, date_tolerance_days, vendor_threshold)
    exceptions = generate_exceptions_nway(all_txns, unmatched, groups, amount_tolerance,
                                          date_tolerance_days, vendor_threshold)

    previous = {e["transaction_id"]: e for e in store.get_exceptions()}
    for exc in exceptions:
        old = previous.get(exc.transaction_id)
        if old:
            exc.ai_explanation = old.get("ai_explanation")
            if old["status"] != ExceptionStatus.OPEN.value:
                exc.status = ExceptionStatus(old["status"])
                exc.resolved_by = old.get("resolved_by")
                exc.resolved_at = old.get("resolved_at")
                exc.resolution = old.get("resolution")

    now = datetime.now().isoformat()
    for g in groups:
        g.created_at = now

    store.clear_results()
    store.save_match_groups(groups)
    store.save_exceptions(exceptions)
    store.save_run(
        run_id=f"run_{datetime.now().strftime('%Y%m%d%H%M%S%f')}",
        ran_at=now,
        params={"amount_tolerance": amount_tolerance, "date_tolerance_days": date_tolerance_days,
                "vendor_threshold": vendor_threshold},
        summary={"signature": _signature(sources)},
    )
    return get_results(store)


# -- results view ---------------------------------------------------------

def get_results(store: ReconStore) -> dict:
    """Everything the UI/agents need, with transaction details already joined in."""
    sources = store.get_sources()
    source_names = {s["id"]: s["name"] for s in sources}
    txns = store.get_transactions()
    txn_map = {t["id"]: t for t in txns}
    last_run = store.get_last_run()
    groups = store.get_match_groups()
    exceptions = store.get_exceptions()

    def view(txn_id: str, source_id: str | None = None) -> dict:
        t = txn_map.get(txn_id)
        if t is None:
            return {"id": txn_id, "source_id": source_id, "source_name": source_names.get(source_id or "", source_id),
                    "date": "", "amount": None, "reference": "", "vendor": "", "description": ""}
        return {"id": t["id"], "source_id": t["source_id"], "source_name": source_names.get(t["source_id"], t["source_id"]),
                "date": t["date"], "amount": t["amount"], "reference": t["reference"],
                "vendor": t["vendor"], "description": t["description"]}

    matched_ids = {m["transaction_id"] for g in groups for m in g["members"]}
    has_run = last_run is not None

    group_views = [{
        "id": g["id"], "type": g["match_type"], "confidence": g["confidence"],
        "criteria": g["match_criteria"],
        "members": [view(m["transaction_id"], m["source_id"]) for m in g["members"]],
    } for g in groups]

    unmatched: dict[str, list[dict]] = {s["id"]: [] for s in sources}
    if has_run:
        for t in txns:
            if t["id"] not in matched_ids and t["source_id"] in unmatched:
                unmatched[t["source_id"]].append(view(t["id"]))

    exception_views = [{
        "id": e["id"], "type": e["type"], "status": e["status"], "reason": e["reason"],
        "confidence": e["confidence"], "resolution": e["resolution"], "resolved_by": e["resolved_by"],
        "resolved_at": e["resolved_at"], "ai_explanation": e["ai_explanation"],
        "transaction": view(e["transaction_id"], e["source_id"]),
        "suggested": [view(tid) for tid in (e["suggested_matches"] or [])],
    } for e in exceptions]

    total = len(txns)
    matched = len(matched_ids)
    summary = {
        "has_run": has_run,
        "stale": bool(has_run and last_run["summary"].get("signature") != _signature(sources)),
        "ran_at": last_run["ran_at"] if has_run else None,
        "params": last_run["params"] if has_run else None,
        "sources": len(sources),
        "total_transactions": total,
        "match_groups": len(groups),
        "matched_transactions": matched,
        "unmatched_transactions": (total - matched) if has_run else 0,
        "exceptions": len(exceptions),
        "open_exceptions": sum(1 for e in exceptions if e["status"] == "open"),
        "match_rate": round(matched / total * 100, 1) if (has_run and total) else 0.0,
    }
    return {
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"],
                     "record_count": s["record_count"], "imported_at": s["imported_at"]} for s in sources],
        "summary": summary,
        "match_groups": group_views,
        "unmatched": unmatched,
        "exceptions": exception_views,
    }


def matched_groups_for_rules(store: ReconStore, limit: int = 20) -> list[dict]:
    """Matched groups with their transactions attached, as input for AI rule generation."""
    txn_map = {t["id"]: t for t in store.get_transactions()}
    out = []
    for g in store.get_match_groups()[:limit]:
        out.append({
            "match_type": g["match_type"], "confidence": g["confidence"],
            "transactions": [txn_map[m["transaction_id"]] for m in g["members"] if m["transaction_id"] in txn_map],
        })
    return out


# -- exceptions -----------------------------------------------------------

def set_exception_status(store: ReconStore, exception_id: str, status: str,
                         resolution: str = "", resolved_by: str = "user") -> dict:
    try:
        ok = store.resolve_exception(exception_id, status, resolution, resolved_by)
    except ValueError as e:
        raise ReconError(str(e)) from e
    if not ok:
        raise ReconError(f"Exception not found: {exception_id}")
    return store.get_exception(exception_id)


def explain(store: ReconStore, exception_id: str) -> dict:
    """AI (or plain fallback) explanation for one exception. Saved when a real LLM produced it."""
    from .ai import explain_exception
    from .llm import get_llm_call

    exc = store.get_exception(exception_id)
    if exc is None:
        raise ReconError(f"Exception not found: {exception_id}")
    txn = next((t for t in store.get_transactions(exc["source_id"]) if t["id"] == exc["transaction_id"]), {})
    source_name = next((s["name"] for s in store.get_sources() if s["id"] == exc["source_id"]), exc["source_id"])
    text = explain_exception(exc, txn, source_name)
    ai_used = get_llm_call() is not None
    if ai_used and not text.startswith("Could not generate explanation"):
        store.save_ai_explanation(exception_id, text)
    return {"exception_id": exception_id, "explanation": text, "ai_used": ai_used}
