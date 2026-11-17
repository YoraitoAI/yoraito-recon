"""Shared reconciliation workflow used by the CLI, the web app and the MCP server.

Keeping ingest -> match -> results in one place means the three interfaces cannot
drift apart (they previously each re-implemented it, and drifted).
"""

from __future__ import annotations

import re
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
    if not transactions:
        hint = f" ({source.warnings[0]})" if source.warnings else ""
        raise ReconError(f"No transactions were found in '{path.name}'{hint}. The file needs a header row with "
                         "date and amount columns and at least one data row.")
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
                       vendor_threshold: float = DEFAULT_VENDOR_SIMILARITY,
                       ignore_sign: bool = False,
                       name: str = "") -> dict:
    """Match across every ingested source and replace the stored results.

    Exceptions a user already resolved/dismissed keep that state if the same transaction is
    still unmatched after the re-run. Every run is also recorded in the history (a re-run with the
    same sources and settings updates that history entry instead of adding a duplicate).
    Returns ``get_results(store)``.
    """
    if amount_tolerance < 0 or date_tolerance_days < 0 or not 0 <= vendor_threshold <= 1:
        raise ReconError("Tolerances must be >= 0 and the vendor threshold must be between 0 and 1.")
    sources = store.get_sources()
    if len(sources) < 2:
        raise ReconError("Need at least 2 sources. Ingest two files first.")

    all_txns = [_to_transactions(store.get_transactions(s["id"])) for s in sources]
    for s, txns in zip(sources, all_txns):
        if not txns:
            raise ReconError(f"Source '{s['name']}' has no transactions. Delete it or upload a file with data.")
    groups, unmatched = run_matching_nway(all_txns, amount_tolerance, date_tolerance_days, vendor_threshold,
                                          ignore_sign)
    exceptions = generate_exceptions_nway(all_txns, unmatched, groups, amount_tolerance,
                                          date_tolerance_days, vendor_threshold, ignore_sign)
    for exc in exceptions:  # show source names, not internal ids, in the explanation
        for s in sources:
            exc.reason = exc.reason.replace(s["id"], f"'{s['name']}'")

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

    run_id = f"run_{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
    params = {"amount_tolerance": amount_tolerance, "date_tolerance_days": date_tolerance_days,
              "vendor_threshold": vendor_threshold, "ignore_sign": bool(ignore_sign)}
    signature = _signature(sources)

    store.clear_results()
    store.save_match_groups(groups)
    store.save_exceptions(exceptions)
    store.save_run(run_id=run_id, ran_at=now, params=params, summary={"signature": signature})
    results = get_results(store)
    _record_history(store, run_id, now, params, signature, sources, results, (name or "").strip())
    return results


# -- history --------------------------------------------------------------

def _file_name(path: str | None, fallback: str) -> str:
    return re.split(r"[\\/]", path)[-1] if path else fallback


def _record_history(store: ReconStore, run_id: str, now: str, params: dict, signature: str,
                    sources: list[dict], results: dict, name: str) -> None:
    src_info = [{"id": s["id"], "name": s["name"], "type": s["type"],
                 "file_name": _file_name(s.get("file_path"), s["name"]),
                 "record_count": s["record_count"], "imported_at": s["imported_at"]} for s in sources]
    existing = store.find_history(signature, params)
    if existing:
        current = store.get_history(existing["id"])
        entry_id, created_at, old_name = current["id"], current["created_at"], current["name"]
    else:
        entry_id, created_at, old_name = f"rec_{datetime.now().strftime('%Y%m%d%H%M%S%f')}", now, ""
    auto_name = " vs ".join(s["name"] for s in src_info[:3]) + (f" +{len(src_info) - 3}" if len(src_info) > 3 else "")
    store.save_history({
        "id": entry_id,
        "name": (name or old_name or auto_name)[:120],
        "run_id": run_id,
        "created_at": created_at,
        "updated_at": now,
        "signature": signature,
        "params": params,
        "summary": results["summary"],
        "sources": src_info,
        "snapshot": results,
    })


def _history_item(entry: dict) -> dict:
    s = entry.get("summary") or {}
    return {"id": entry["id"], "name": entry["name"], "created_at": entry["created_at"],
            "updated_at": entry.get("updated_at"), "params": entry.get("params"),
            "sources": entry.get("sources") or [],
            "total_transactions": s.get("total_transactions", 0),
            "matched_transactions": s.get("matched_transactions", 0),
            "match_rate": s.get("match_rate", 0.0), "match_groups": s.get("match_groups", 0),
            "exceptions": s.get("exceptions", 0), "open_exceptions": s.get("open_exceptions", 0)}


def list_history(store: ReconStore) -> list[dict]:
    return [_history_item(e) for e in store.list_history()]


def get_history_entry(store: ReconStore, history_id: str) -> dict:
    entry = store.get_history(history_id)
    if entry is None:
        raise ReconError(f"History entry not found: {history_id}")
    return {**_history_item(entry), "snapshot": entry["snapshot"]}


def rename_history_entry(store: ReconStore, history_id: str, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise ReconError("Name cannot be empty.")
    if not store.rename_history(history_id, name[:120]):
        raise ReconError(f"History entry not found: {history_id}")
    return _history_item(store.get_history(history_id))


def delete_history_entry(store: ReconStore, history_id: str) -> None:
    if not store.delete_history(history_id):
        raise ReconError(f"History entry not found: {history_id}")


def _sync_history_exception(store: ReconStore, exception_id: str) -> None:
    """Copy an exception's current state into the history entry of the latest run."""
    run = store.get_last_run()
    exc = store.get_exception(exception_id)
    if not run or not exc:
        return
    entry = store.get_history_for_run(run["id"])
    if not entry:
        return
    snap = entry["snapshot"]
    for e in snap.get("exceptions", []):
        if e["id"] == exception_id:
            for k in ("status", "resolution", "resolved_by", "resolved_at", "ai_explanation"):
                e[k] = exc[k]
    open_n = sum(1 for e in snap.get("exceptions", []) if e["status"] == "open")
    snap.setdefault("summary", {})["open_exceptions"] = open_n
    entry["summary"] = {**(entry.get("summary") or {}), "open_exceptions": open_n}
    store.save_history(entry)


def build_excel(store: ReconStore, history_id: str | None = None) -> tuple[str, bytes]:
    """Excel reconciliation workbook for the live results or a saved history entry -> (filename, bytes)."""
    from .export import build_workbook, workbook_filename

    if history_id:
        entry = get_history_entry(store, history_id)
        results, name = entry["snapshot"], entry["name"]
        created = entry["updated_at"] or entry["created_at"]
        source_files = entry["sources"]
    else:
        results = get_results(store)
        if not results["summary"]["has_run"]:
            raise ReconError("Nothing to export yet - run matching first.")
        hist = store.get_history_for_run(store.get_last_run()["id"])
        name = hist["name"] if hist else "Reconciliation"
        created = results["summary"]["ran_at"]
        source_files = hist["sources"] if hist else []
    return workbook_filename(name, created), build_workbook(results, name=name, generated_for=created,
                                                            source_files=source_files)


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

    src_order = {s["id"]: i for i, s in enumerate(sources)}
    type_order = {"exact": 0, "fuzzy": 1, "partial": 2, "combination": 3}
    group_views = []
    for g in groups:
        members = sorted((view(m["transaction_id"], m["source_id"]) for m in g["members"]),
                         key=lambda v: (src_order.get(v["source_id"], 99), v["date"] or "", v["reference"] or "", v["id"]))
        group_views.append({"id": g["id"], "type": g["match_type"], "confidence": g["confidence"],
                            "criteria": g["match_criteria"], "members": members})
    # stable, human-friendly order (so "G001" means the same thing every time)
    group_views.sort(key=lambda g: (type_order.get(g["type"], 9), g["members"][0]["date"] or "",
                                    g["members"][0]["reference"] or "", g["members"][0]["id"]))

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
    by_type: dict[str, int] = {}
    for g in groups:
        by_type[g["match_type"]] = by_type.get(g["match_type"], 0) + 1
    summary = {
        "has_run": has_run,
        "stale": bool(has_run and last_run["summary"].get("signature") != _signature(sources)),
        "ran_at": last_run["ran_at"] if has_run else None,
        "params": last_run["params"] if has_run else None,
        "sources": len(sources),
        "total_transactions": total,
        "match_groups": len(groups),
        "groups_by_type": by_type,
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
    _sync_history_exception(store, exception_id)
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
        _sync_history_exception(store, exception_id)
    return {"exception_id": exception_id, "explanation": text, "ai_used": ai_used}
