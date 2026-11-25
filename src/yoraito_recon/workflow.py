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
from .parser import parse_files
from .storage import ReconStore


class ReconError(ValueError):
    """A user-correctable problem (bad input, not enough sources, unknown id)."""


# -- ingest ---------------------------------------------------------------

def ingest_file(store: ReconStore, path: str | Path, source_type: str = "gl",
                source_name: str | None = None,
                column_mapping: dict[str, str] | None = None) -> dict:
    """Parse a file and save it as a source. Returns a JSON-friendly summary."""
    return ingest_files(store, [path], source_type, source_name, column_mapping)


def ingest_files(store: ReconStore, paths: list[str | Path], source_type: str = "gl",
                 source_name: str | None = None,
                 column_mapping: dict[str, str] | None = None) -> dict:
    """Parse one or more files of the same layout (e.g. a bank statement per month) into ONE source."""
    try:
        st = SourceType(source_type)
    except ValueError:
        raise ReconError(f"Unknown source type {source_type!r}. Use one of: "
                         + ", ".join(t.value for t in SourceType))
    paths = [Path(p) for p in paths]
    if not paths:
        raise ReconError("No files were given.")
    for path in paths:
        if not path.exists():
            raise ReconError(f"File not found: {path}")
    try:
        source, transactions = parse_files(paths, st, column_mapping, source_name or None)
    except (ValueError, ImportError) as e:
        raise ReconError(str(e)) from e
    if not transactions:
        hint = f" ({source.warnings[0]})" if source.warnings else ""
        raise ReconError(f"No transactions were found in '{paths[0].name}'{hint}. The file needs a header row with "
                         "date and amount columns and at least one data row.")

    already = any(s["id"] == source.id for s in store.get_sources())
    store.save_source(source)
    store.save_transactions(transactions)
    return {
        "source_id": source.id,
        "source_name": source.name,
        "source_type": source.type.value,
        "record_count": len(transactions),
        "file_count": len(paths),
        "columns": source.column_mapping,
        "warnings": source.warnings,
        "already_imported": already,
    }


def preview(path: str | Path, source_type: str = "gl", column_mapping: dict[str, str] | None = None) -> dict:
    """How a file would be read (header row, detected / used column mapping, sample rows, stats, warnings)."""
    from .parser import preview_file
    try:
        st = SourceType(source_type)
    except ValueError:
        raise ReconError(f"Unknown source type {source_type!r}. Use one of: " + ", ".join(t.value for t in SourceType))
    try:
        return preview_file(Path(path), st, column_mapping)
    except (ValueError, ImportError) as e:
        raise ReconError(str(e)) from e


# -- matching -------------------------------------------------------------

def _to_transactions(rows: list[dict]) -> list[Transaction]:
    fields = Transaction.__dataclass_fields__
    return [Transaction(**{k: v for k, v in r.items() if k in fields}) for r in rows]


def _out_of_scope_signs(sources: list[dict], rows_by_source: list[list[dict]], ignore_sign: bool) -> dict[str, str]:
    """Sources that carry BOTH money in and money out where the other files carry only one direction.

    A bank statement has deposits and withdrawals; bookings and payments only have receipts. The withdrawals can never
    match anything, so they are out of scope (not failures). Returns ``{source_id: "negative" | "positive"}``.
    """
    if ignore_sign or len(sources) < 2:
        return {}
    scope: dict[str, str] = {}
    for i, s in enumerate(sources):
        mine = rows_by_source[i]
        pos = sum(1 for t in mine if t["amount"] > 0)
        neg = sum(1 for t in mine if t["amount"] < 0)
        if not pos or not neg:
            continue
        others = [t for j, rows in enumerate(rows_by_source) if j != i for t in rows]
        o_pos = sum(1 for t in others if t["amount"] > 0)
        o_neg = sum(1 for t in others if t["amount"] < 0)
        total = o_pos + o_neg
        if not total:
            continue
        if o_neg / total < 0.02 <= o_pos / total:
            scope[s["id"]] = "negative"
        elif o_pos / total < 0.02 <= o_neg / total:
            scope[s["id"]] = "positive"
    return scope


def _is_out_of_scope(t: dict, scope: dict[str, str], period: dict | None = None) -> bool:
    kind = scope.get(t["source_id"])
    if (kind == "negative" and t["amount"] < 0) or (kind == "positive" and t["amount"] > 0):
        return True
    if period and re.fullmatch(r"\d{4}-\d{2}-\d{2}", t.get("date") or ""):     # outside the dates every file covers
        return t["date"] < period["from"] or t["date"] > period["to"]
    return False


def _common_period(rows_by_source: list[list[dict]]) -> dict | None:
    """The dates that EVERY file covers (e.g. one month of bank statement against a ledger of 22 months).
    Rows outside it cannot be reconciled because some file has nothing for those dates, so they are not compared.
    Returns ``{"from", "to"}`` or None when the files do not overlap."""
    ranges = []
    for rows in rows_by_source:
        ds = sorted(t["date"] for t in rows if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t.get("date") or ""))
        if not ds:
            return None
        ranges.append((ds[0], ds[-1]))
    lo, hi = max(r[0] for r in ranges), min(r[1] for r in ranges)
    return {"from": lo, "to": hi} if lo <= hi else None


def _drop_batches_already_matched(totals: list[dict], one_to_one: set[str]) -> list[dict]:
    """A settlement "batch" row only makes sense for items that are NOT already paired one-to-one.

    A real batch is a bank credit equal to the sum of items that found no partner of their own. A row made mostly of
    items that DO have an exact / fuzzy partner is not a batch: comparing the day's (or the ledger name's) total with
    one credit would only invent a difference. Such rows are dropped (and links left with no rows disappear)."""
    from .totals import _summarise

    def mostly_free(row: dict) -> bool:
        ids = (row.get("a_ids") or []) + (row.get("b_ids") or [])
        return not ids or sum(1 for i in ids if i not in one_to_one) * 2 > len(ids)

    out = []
    for link in totals:
        if link.get("kind") != "settlement":
            out.append(link)
            continue
        rows = [r for r in link["rows"] if mostly_free(r)]
        if rows:
            out.append({**link, "rows": rows, "summary": _summarise(rows)})
    return out


def _signature(sources: list[dict]) -> str:
    return "|".join(f"{s['id']}:{s['record_count']}" for s in sorted(sources, key=lambda s: s["id"]))


def run_reconciliation(store: ReconStore,
                       amount_tolerance: float = DEFAULT_AMOUNT_TOLERANCE,
                       date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
                       vendor_threshold: float = DEFAULT_VENDOR_SIMILARITY,
                       ignore_sign: bool = False,
                       name: str = "",
                       engine: str = "rules",
                       min_probability: float = 0.7,
                       totals_tolerance_pct: float = 0.1,
                       period_scope: bool = False) -> dict:
    """Match across every ingested source and replace the stored results.

    Exceptions a user already resolved/dismissed keep that state if the same transaction is
    still unmatched after the re-run. Every run is also recorded in the history (a re-run with the
    same sources and settings updates that history entry instead of adding a duplicate).
    ``engine="probabilistic"`` adds a Splink pass after the rules; if it cannot run, the reason is reported in
    ``summary["notes"]`` and the rules result is used. Returns ``get_results(store)``.
    """
    if amount_tolerance < 0 or date_tolerance_days < 0 or not 0 <= vendor_threshold <= 1:
        raise ReconError("Tolerances must be >= 0 and the vendor threshold must be between 0 and 1.")
    if engine not in ("rules", "probabilistic"):
        raise ReconError(f"Unknown engine {engine!r}. Use 'rules' or 'probabilistic'.")
    if not 0 < min_probability < 1:
        raise ReconError("The probability threshold must be between 0 and 1 (exclusive).")
    if not 0 <= totals_tolerance_pct <= 50:
        raise ReconError("The totals tolerance must be between 0 and 50 percent.")
    sources = store.get_sources()
    if len(sources) < 2:
        raise ReconError("Need at least 2 sources. Ingest two files first.")

    rows_by_source = [store.get_transactions(s["id"]) for s in sources]
    for s, rows in zip(sources, rows_by_source):
        if not rows:
            raise ReconError(f"Source '{s['name']}' has no transactions. Delete it or upload a file with data.")
    # which column links these files? Found from the values, so renamed headers do not break the link.
    from .linking import apply_keys, discover_keys, link_references_in_text
    discovery = discover_keys(sources, [t for rows in rows_by_source for t in rows])
    for rows in rows_by_source:
        apply_keys(rows, discovery["keys"])
    notes: list[str] = list(discovery["notes"])
    in_text = link_references_in_text(rows_by_source)
    if in_text:
        notes.append(f"{in_text:,} row(s) had no reference; one was found written inside their description "
                     "and matches a reference in another file, so it was used.")

    # money in one direction only in the other files (e.g. bank withdrawals): never comparable, so out of scope
    scope = _out_of_scope_signs(sources, rows_by_source, ignore_sign)
    period = _common_period(rows_by_source) if period_scope else None
    if period_scope and period is None:
        notes.append("'Only compare the dates every file covers' was skipped: the files do not share any dates.")
    elif period:
        for s, rows in zip(sources, rows_by_source):
            n = sum(1 for t in rows if _is_out_of_scope(t, {}, period))
            if n:
                notes.append(f"{n:,} '{s['name']}' row(s) dated outside {period['from']} to {period['to']} "
                             "(the dates every file covers) were not compared.")
    for s, rows in zip(sources, rows_by_source):
        n = sum(1 for t in rows if _is_out_of_scope(t, scope))
        if n:
            direction = "money out (withdrawals)" if scope[s["id"]] == "negative" else "money in (deposits)"
            notes.append(f"{n:,} '{s['name']}' row(s) of {direction} were not compared: none of the other files contain any.")

    # compare totals (batches, instalments, direct payments) first: what a total explains is not an exception
    from .checks import run_checks
    from .totals import compute_totals, legs_by_txn
    checks = run_checks(sources, rows_by_source)
    try:
        totals = compute_totals(sources, [t for rows in rows_by_source for t in rows if not _is_out_of_scope(t, {}, period)],
                                amount_tolerance,
                                date_tolerance_days, ignore_sign, totals_tolerance_pct)
    except Exception as e:                     # totals are an extra view: never fail the reconciliation because of them
        totals = []
        notes.append(f"Totals could not be computed ({type(e).__name__}: {e}).")
    legs = legs_by_txn(totals)

    all_txns = [_to_transactions([t for t in rows if not _is_out_of_scope(t, scope, period)]) for rows in rows_by_source]
    groups, unmatched = run_matching_nway(all_txns, amount_tolerance, date_tolerance_days, vendor_threshold,
                                          ignore_sign, engine, min_probability, notes)
    one_to_one = {m.transaction_id for g in groups if g.match_type.value in ("exact", "fuzzy") for m in g.members}
    totals = _drop_batches_already_matched(totals, one_to_one)
    legs = legs_by_txn(totals)
    exceptions = generate_exceptions_nway(all_txns, unmatched, groups, amount_tolerance,
                                          date_tolerance_days, vendor_threshold, ignore_sign)
    # only what has NO counterpart anywhere is an exception: an item inside a deal, a batch or a direct payment has one
    exceptions = [e for e in exceptions if e.transaction_id not in legs]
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
              "vendor_threshold": vendor_threshold, "ignore_sign": bool(ignore_sign),
              "engine": engine, "min_probability": min_probability, "totals_tolerance_pct": totals_tolerance_pct}
    if period_scope:
        params["period_scope"] = True      # only recorded when on, so older history entries keep matching their settings
    signature = _signature(sources)

    store.clear_results()
    store.save_match_groups(groups)
    store.save_exceptions(exceptions)
    store.save_run(run_id=run_id, ran_at=now, params=params,
                   summary={"signature": signature, "notes": notes, "keys": discovery["keys"], "scope": scope, "period": period,
                            "totals": totals, "checks": checks})
    results = get_results(store)
    history_id = _record_history(store, run_id, now, params, signature, sources, results, (name or "").strip())
    from . import signoff
    signoff.after_run(store, history_id, results)       # audit the run; drop a sign-off about different results
    return results


# -- history --------------------------------------------------------------

def _file_name(path: str | None, fallback: str) -> str:
    return re.split(r"[\\/]", path)[-1] if path else fallback


def _record_history(store: ReconStore, run_id: str, now: str, params: dict, signature: str,
                    sources: list[dict], results: dict, name: str) -> str:
    """Save the run in History (or update the entry for the same files and settings) and return its id."""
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
    return entry_id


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
    if last_run:                                   # show the same linking column the run used
        from .linking import apply_keys
        apply_keys(txns, (last_run["summary"] or {}).get("keys") or {})
        txn_map = {t["id"]: t for t in txns}
    run_summary = (last_run["summary"] or {}) if last_run else {}
    scope = run_summary.get("scope") or {}
    period = run_summary.get("period") or None
    oos_ids = {t["id"] for t in txns if _is_out_of_scope(t, scope, period)}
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
    type_order = {"exact": 0, "fuzzy": 1, "probabilistic": 2, "partial": 3, "combination": 4}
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
    out_of_scope: dict[str, list[dict]] = {s["id"]: [] for s in sources}
    if has_run:
        for t in txns:
            if t["source_id"] not in unmatched:
                continue
            if t["id"] in oos_ids:
                out_of_scope[t["source_id"]].append(view(t["id"]))
            elif t["id"] not in matched_ids:
                unmatched[t["source_id"]].append(view(t["id"]))

    exception_views = [{
        "id": e["id"], "type": e["type"], "status": e["status"], "reason": e["reason"],
        "confidence": e["confidence"], "resolution": e["resolution"], "resolved_by": e["resolved_by"],
        "resolved_at": e["resolved_at"], "ai_explanation": e["ai_explanation"],
        "transaction": view(e["transaction_id"], e["source_id"]),
        "suggested": [view(tid) for tid in (e["suggested_matches"] or [])],
    } for e in exceptions]

    total = len(txns) - len(oos_ids)               # out-of-scope rows are not part of the comparison
    matched = len(matched_ids)
    by_type: dict[str, int] = {}
    for g in groups:
        by_type[g["match_type"]] = by_type.get(g["match_type"], 0) + 1
    summary = {
        "has_run": has_run,
        "stale": bool(has_run and last_run["summary"].get("signature") != _signature(sources)),
        "ran_at": last_run["ran_at"] if has_run else None,
        "params": last_run["params"] if has_run else None,
        "notes": (last_run["summary"].get("notes") or []) if has_run else [],
        "sources": len(sources),
        "total_transactions": total,
        "match_groups": len(groups),
        "groups_by_type": by_type,
        "low_confidence_groups": sum(1 for g in groups if g["confidence"] < 0.6),
        "matched_transactions": matched,
        "unmatched_transactions": (total - matched) if has_run else 0,
        "exceptions": len(exceptions),
        "open_exceptions": sum(1 for e in exceptions if e["status"] == "open"),
        "match_rate": round(matched / total * 100, 1) if (has_run and total) else 0.0,
    }
    totals: list[dict] = []
    if has_run:
        from .totals import ATTENTION, compute_totals, covered_ids
        totals = run_summary.get("totals")
        if totals is None:                          # a run saved before totals were stored with it
            p = last_run["params"] or {}
            totals = compute_totals(sources, txns, p.get("amount_tolerance", 0.01), p.get("date_tolerance_days", 3),
                                    bool(p.get("ignore_sign")), p.get("totals_tolerance_pct", 0.1))
        from .totals import difference_kind, difference_rows, legs_by_txn
        legs = legs_by_txn(totals)
        in_scope = [t for t in txns if t["id"] not in oos_ids]
        has_counterpart = [t for t in in_scope if t["id"] in matched_ids or t["id"] in legs]
        # fully reconciled: matched, or at least one link balances (a payment in a matched settlement batch is accounted for
        # even when its deal is still part-paid - that difference belongs to the booking)
        fully = [t for t in in_scope if t["id"] in matched_ids or any(x["ok"] for x in legs.get(t["id"], []))]
        # 'To review' must list EVERY item with no counterpart. A run saved by an older version may have dropped some from
        # its exceptions; add them back so the count and the sheet always agree.
        no_cp_ids = {t["id"] for t in in_scope} - {t["id"] for t in has_counterpart}
        listed = {e["transaction"]["id"] for e in exception_views}
        for t in in_scope:
            if t["id"] in no_cp_ids and t["id"] not in listed:
                exception_views.append({
                    "id": f"auto_{t['id']}", "type": "unmatched", "status": "open",
                    "reason": "No counterpart in any file: no shared ID, settlement batch or name links it to anything.",
                    "confidence": 0.0, "resolution": None, "resolved_by": None, "resolved_at": None, "ai_explanation": None,
                    "transaction": view(t["id"]), "suggested": []})
        summary["exceptions"] = len(exception_views)
        summary["open_exceptions"] = sum(1 for e in exception_views if e["status"] == "open")
        diff_rows = list(difference_rows(totals, no_cp_ids))
        differences = len(diff_rows)
        by_kind: dict[str, int] = {}
        for l_, r_ in diff_rows:
            k_ = difference_kind(l_, r_)
            by_kind[k_] = by_kind.get(k_, 0) + 1
        summary["differences_by_kind"] = by_kind
        summary["out_of_scope"] = len(oos_ids)
        summary["with_counterpart"] = len(has_counterpart)
        summary["fully_reconciled"] = len(fully)
        summary["no_counterpart"] = len(in_scope) - len(has_counterpart)
        summary["differences"] = differences
        summary["reconciled_rate"] = round(len(has_counterpart) / len(in_scope) * 100, 1) if in_scope else 0.0
        summary["covered_by_totals"] = len(has_counterpart) - len([t for t in in_scope if t["id"] in matched_ids])
        summary["totals_attention"] = differences
        summary["to_review"] = summary["open_exceptions"]
        summary["checks"] = run_summary.get("checks") or []
    else:
        summary.update({"out_of_scope": 0, "covered_by_totals": 0, "totals_attention": 0, "to_review": 0, "with_counterpart": 0,
                        "fully_reconciled": 0, "no_counterpart": 0, "differences": 0, "reconciled_rate": 0.0, "checks": [],
                        "differences_by_kind": {}})
    return {
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"],
                     "record_count": s["record_count"], "imported_at": s["imported_at"]} for s in sources],
        "summary": summary,
        "match_groups": group_views,
        "unmatched": unmatched,
        "out_of_scope": out_of_scope,
        "exceptions": exception_views,
        "totals": totals,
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
    before = store.get_exception(exception_id)
    try:
        ok = store.resolve_exception(exception_id, status, resolution, resolved_by)
    except ValueError as e:
        raise ReconError(str(e)) from e
    if not ok:
        raise ReconError(f"Exception not found: {exception_id}")
    _sync_history_exception(store, exception_id)
    from . import signoff
    action = {"resolved": "resolved", "dismissed": "dismissed", "open": "reopened"}[status]
    t = (store._fetch("SELECT date, amount, reference FROM transactions WHERE id = ?", [before["transaction_id"]]) or [{}])[0]
    store.add_audit(resolved_by or "user", f"exception.{action}", "exception", exception_id, signoff.live_history_id(store),
                    {"from": before["status"], "to": status, "note": resolution or "",
                     "date": t.get("date"), "amount": t.get("amount"), "reference": t.get("reference")})
    if before["status"] != status:                     # the reviewed content changed: a sign-off no longer applies
        signoff.invalidate_if_signed(store, f"Exception {exception_id} was {action} after sign-off.")
    return store.get_exception(exception_id)


def get_checks(store: ReconStore, history_id: str | None = None) -> dict:
    """The reliability battery for the live results, or for a saved run when ``history_id`` is given."""
    from . import signoff
    from .reliability import run_battery
    if history_id is None and signoff.live_history_id(store) is None:
        return run_battery(get_results(store))
    return run_battery(signoff.results_for(store, signoff.resolve_history_id(store, history_id)))


def get_queries(store: ReconStore, history_id: str | None = None, polish: bool = False) -> dict:
    """Clarification requests for the open items of the live results or of a saved run."""
    from . import signoff
    from .queries import build_queries
    if history_id is None and signoff.live_history_id(store) is None:
        return build_queries(get_results(store), polish)
    return build_queries(signoff.results_for(store, signoff.resolve_history_id(store, history_id)), polish)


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


# -- probabilistic engine & duplicates -------------------------------------

def engine_status() -> dict:
    """Whether the optional Splink engine is available (no network, no data)."""
    from . import probabilistic as P
    return {"installed": P.is_installed(), "version": P.version(), "min_records": P.MIN_RECORDS,
            "install_hint": None if P.is_installed() else 'pip install "yoraito-recon[probabilistic]"'}


def find_duplicates(store: ReconStore, min_probability: float = 0.85) -> dict:
    """Items that look like the same transaction entered twice within one source (needs no AI).

    Uses a Splink model when it is installed and the source is large enough, otherwise a deterministic rule
    (same amount and same reference or vendor, dates within 3 days).
    """
    from . import probabilistic as P
    if not 0 < min_probability < 1:
        raise ReconError("The probability threshold must be between 0 and 1 (exclusive).")

    def view(t: Transaction, source_name: str) -> dict:
        return {"id": t.id, "source_id": t.source_id, "source_name": source_name, "date": t.date,
                "amount": t.amount, "reference": t.reference, "vendor": t.vendor, "description": t.description}

    found = []
    for src in store.get_sources():
        txns = _to_transactions(store.get_transactions(src["id"]))
        for d in P.find_possible_duplicates(txns, min_probability):
            found.append({"source_id": src["id"], "source_name": src["name"], "probability": round(d["probability"], 3),
                          "method": d["method"], "a": view(d["a"], src["name"]), "b": view(d["b"], src["name"])})
    found.sort(key=lambda x: (-x["probability"], x["source_name"], x["a"]["date"]))
    return {"duplicates": found, "engine": engine_status()}
