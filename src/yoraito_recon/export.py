"""Excel reconciliation workbook.

``build_workbook`` turns a results dict (the shape returned by ``workflow.get_results``, which is also what a history
entry stores) into an ``.xlsx`` file. Each sheet answers one question:

* **Summary**         - did it reconcile, input-file integrity checks, what each comparison found, coverage per file
* **To review**       - ONLY the items that have no counterpart anywhere (with hints and the closest candidate)
* **Differences**     - groups that are matched but whose totals differ (outstanding deals, overpaid, short settlements)
* **Full matches**    - one item = one item (same ID, or same amount/date/name)
* **Partial matches** - one item = several items: instalments of a deal, a settlement batch, a balance paid in chunks
* **Totals - ...**    - the aggregate comparisons in full
* one sheet **per file** - every row of that file and its status
"""

from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .totals import legs_by_txn

_HEADER_FILL = PatternFill("solid", fgColor="3B4CCA")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_TITLE_FONT = Font(bold=True, size=16, color="1A1A2E")
_BOLD = Font(bold=True)
_H2 = Font(bold=True, size=12)
_FILL = {
    "matched": PatternFill("solid", fgColor="E3F4E6"),
    "matched_alt": PatternFill("solid", fgColor="F1FAF2"),
    "partial": PatternFill("solid", fgColor="E6ECFF"),
    "partial_alt": PatternFill("solid", fgColor="F2F5FF"),
    "diff": PatternFill("solid", fgColor="FFF0C2"),
    "open": PatternFill("solid", fgColor="FDE7E7"),
    "closed": PatternFill("solid", fgColor="EEEEEE"),
    "close": PatternFill("solid", fgColor="EAF5D5"),
    "ok": PatternFill("solid", fgColor="D4EDDA"),
    "warn": PatternFill("solid", fgColor="FFF3CD"),
}
_TOP = Border(top=Side(style="thin", color="999999"))
_MONEY = '#,##0.00;[Red]-#,##0.00'
_TYPE_LABEL = {"exact": "Exact", "fuzzy": "Fuzzy", "probabilistic": "Probabilistic (Splink)",
               "partial": "Partial (one-to-many)", "combination": "Combination (many-to-many)", "rule": "Rule"}
_EXC_LABEL = {"unmatched": "No counterpart", "amount_mismatch": "Amount differs",
              "date_mismatch": "Date too far apart", "vendor_mismatch": "Name differs"}
_SUPPORT_LABEL = {"reference": "Shared ID", "name": "Shared name", "none": "Amounts and dates only", "": "Amounts and dates only"}
_KIND_SHEET = {"reference": "Totals - by ID", "settlement": "Totals - batches", "residual": "Totals - direct pay"}
_KIND_LABEL = {"reference": "Instalments of one ID", "settlement": "Settlement batch", "residual": "Direct payment(s) by name"}
_FULL_TYPES = ("exact", "fuzzy", "probabilistic")


def _put(ws, row: int, col: int, value, *, fmt: str | None = None, font=None, fill=None, wrap=False):
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
    cell = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        cell.data_type = "s"          # never let imported text be evaluated as a formula
    if fmt:
        cell.number_format = fmt
    if font:
        cell.font = font
    if fill:
        cell.fill = fill
    if wrap:
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    return cell


def _table(ws, start_row: int, headers: list[str], rows: list[list], *, money_cols: set[int] = frozenset(),
           fills: list | None = None, tops: list[bool] | None = None, wrap_cols: set[int] = frozenset()) -> int:
    """Write a header + rows table, return the next free row. ``money_cols`` are 0-based indexes."""
    for c, h in enumerate(headers, 1):
        _put(ws, start_row, c, h, font=_HEADER_FONT, fill=_HEADER_FILL, wrap=True)
    r = start_row + 1
    for i, row in enumerate(rows):
        for c, v in enumerate(row, 1):
            cell = _put(ws, r, c, v, fmt=_MONEY if (c - 1) in money_cols else None,
                        fill=fills[i] if fills else None, wrap=(c - 1) in wrap_cols)
            if tops and tops[i]:
                cell.border = _TOP
        r += 1
    return r


def _widths(ws, caps: dict[int, int] | None = None, default_cap: int = 60) -> None:
    widths: dict[int, int] = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is None:
                continue
            n = max(len(line) for line in str(cell.value).split("\n"))
            widths[cell.column] = max(widths.get(cell.column, 8), min(n + 2, (caps or {}).get(cell.column, default_cap)))
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = w


def _finish(ws, rows: list, header_row: int = 1, caps: dict[int, int] | None = None) -> None:
    ws.freeze_panes = f"A{header_row + 1}"
    if rows:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(ws.max_column)}{header_row + len(rows)}"
    _widths(ws, caps)


def _sheet_title(name: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "", name or "").strip("' ")[:27] or "Source"
    title, n = base, 2
    while title.lower() in used:
        title = f"{base} {n}"
        n += 1
    used.add(title.lower())
    return title


def workbook_filename(name: str, when: str | None = None) -> str:
    digits = re.sub(r"\D", "", when or "")[:12]
    stamp = f"{digits[:8]}-{digits[8:12]}" if len(digits) >= 12 else datetime.now().strftime("%Y%m%d-%H%M")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", name or "").strip("-")[:40] or "reconciliation"
    return f"reconciliation_{slug}_{stamp}.xlsx"


def _nice_time(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%d %b %Y %H:%M")
    except ValueError:
        return str(iso)


def _line(t: dict | None) -> str:
    if not t:
        return ""
    amt = "" if t.get("amount") is None else f"{t['amount']:,.2f}"
    return " | ".join(x for x in (t.get("source_name"), t.get("date"), amt, t.get("reference"), t.get("vendor")) if x)


def _status_label(link: dict, status: str) -> str:
    a, b = link["a_source"], link["b_source"]
    return {"balanced": "Balanced", "close": "Close (within tolerance)", "a_higher": f"{a} higher", "b_higher": f"{b} higher",
            "only_a": f"Only in {a}", "only_b": f"Only in {b}"}[status]


def _meaning(link: dict, r: dict) -> str:
    """Plain-language meaning of a totals row that is not balanced."""
    a, b, kind, st, d = link["a_source"], link["b_source"], link["kind"], r["status"], abs(r["difference"])
    if kind == "reference":
        return {"a_higher": f"Still outstanding: {d:,.2f} not yet paid",
                "b_higher": f"Paid {d:,.2f} more than booked",
                "only_a": f"No payment found in {b} or the bank",
                "only_b": f"Payments in {b} for an ID that is not in {a} (booked outside this file's period?)"}.get(st, "")
    if kind == "settlement":
        return {"a_higher": f"The bank credit is {d:,.2f} short of the batch",
                "b_higher": f"The bank credit is {d:,.2f} more than the batch",
                "only_a": f"No bank credit found for this batch (paid after the statement ends?)",
                "only_b": "No batch explains this credit"}.get(st, "")
    if kind == "residual" and st == "a_higher":
        return f"Part payment: {d:,.2f} still outstanding"
    return ""


def _link_fill(status: str):
    return {"balanced": _FILL["matched"], "close": _FILL["close"], "a_higher": _FILL["warn"], "b_higher": _FILL["warn"],
            "only_a": _FILL["open"], "only_b": _FILL["closed"]}[status]


def _link_sentence(link: dict) -> str:
    sm, a, b = link["summary"], link["a_source"], link["b_source"]
    rows = link["rows"]
    if link["kind"] == "residual":
        kinds = {k: sum(1 for r in rows if r.get("payment") == k) for k in ("full", "chunks", "part")}
        return (f"{sm['rows']:,} booking balance(s) on '{a}' matched to direct payments into '{b}' by name: {kinds['full']} single "
                f"payment(s), {kinds['chunks']} paid in chunks, {kinds['part']} part payment(s) ({sm['b_total']:,.2f} in total).")
    higher_a = sum(r["difference"] for r in rows if r["status"] == "a_higher")
    higher_b = -sum(r["difference"] for r in rows if r["status"] == "b_higher")
    parts = [f"{sm['balanced']:,} balanced"]
    if sm["close"]:
        parts.append(f"{sm['close']:,} close (within tolerance)")
    if sm["a_higher"]:
        parts.append(f"{sm['a_higher']:,} where '{a}' is higher ({higher_a:,.2f} in total)")
    if sm["b_higher"]:
        parts.append(f"{sm['b_higher']:,} where '{b}' is higher ({higher_b:,.2f} in total)")
    if sm["only_a"]:
        parts.append(f"{sm['only_a']:,} only in '{a}'")
    if sm["only_b"]:
        parts.append(f"{sm['only_b']:,} only in '{b}'")
    return f"{sm['rows']:,} row(s): " + "; ".join(parts) + "."


def build_workbook(results: dict, name: str = "Reconciliation", generated_for: str | None = None,
                   source_files: list[dict] | None = None) -> bytes:
    """Build the workbook and return the ``.xlsx`` bytes."""
    summary = results.get("summary", {})
    params = summary.get("params") or {}
    ignore_sign = bool(params.get("ignore_sign"))
    sources = results.get("sources", [])
    groups = results.get("match_groups", [])
    unmatched = results.get("unmatched", {})
    out_of_scope = results.get("out_of_scope", {})
    exceptions = results.get("exceptions", [])
    totals = results.get("totals") or []
    files = {f["id"]: f.get("file_name") for f in (source_files or [])}
    legs = legs_by_txn(totals)

    # every transaction as a view, by id
    views: dict[str, dict] = {}
    for g in groups:
        for m in g["members"]:
            views[m["id"]] = m
    for lst in list(unmatched.values()) + list(out_of_scope.values()):
        for t in lst:
            views[t["id"]] = t
    oos_ids = {t["id"] for rows in out_of_scope.values() for t in rows}
    exc_by_txn = {e["transaction"]["id"]: e for e in exceptions}
    in_engine = {m["id"] for g in groups for m in g["members"]}

    # totals rows that list a side without a counterpart carry hints for those items
    hint_of: dict[str, str] = {}
    for link in totals:
        for r in link["rows"]:
            if r.get("hint"):
                for tid in list(r.get("a_ids", [])) + list(r.get("b_ids", [])):
                    hint_of[tid] = r["hint"]

    def amount_for_sum(t: dict) -> float:
        return abs(t.get("amount") or 0.0) if ignore_sign else (t.get("amount") or 0.0)

    # ---- groups for the Full / Partial sheets: engine groups + composites from the totals
    full_rows: list[dict] = [{"label": "", "kind": _TYPE_LABEL.get(g["type"], g["type"]), "confidence": g["confidence"],
                              "members": g["members"], "evidence": (g.get("criteria") or {}).get("evidence"), "result": "Complete"}
                             for g in groups if g["type"] in _FULL_TYPES]
    part_rows: list[dict] = []
    for g in groups:
        if g["type"] in _FULL_TYPES:
            continue
        support = (g.get("criteria") or {}).get("support", "")
        part_rows.append({"label": "", "kind": "One-to-many" if g["type"] == "partial" else "Many-to-many", "confidence": g["confidence"],
                          "support": _SUPPORT_LABEL.get(support, ""), "members": g["members"], "result": "Complete",
                          "whole": g["members"][0]["id"] if g["type"] == "partial" else None})
    for link in totals:
        for r in link["rows"]:
            if r["status"] in ("only_a", "only_b"):
                continue
            ids = list(r.get("a_ids", [])) + list(r.get("b_ids", []))
            if link["kind"] == "residual":
                ids = list(r.get("a_ids", [])) + list(r.get("b_ids", []))
            if not ids or all(i in in_engine for i in ids):
                continue
            members = [views[i] for i in ids if i in views]
            result = "Complete" if r["status"] == "balanced" else ("Close" if r["status"] == "close" else _meaning(link, r))
            entry = {"label": "", "kind": _KIND_LABEL[link["kind"]], "confidence": r.get("probability", 1.0 if r["status"] == "balanced" else 0.9),
                     "support": {"reference": "Shared ID", "settlement": f"Settlement batch ({link.get('group_column', '')})",
                                 "residual": "Shared name"}[link["kind"]],
                     "members": members, "result": result, "key": r["key"], "difference": r["difference"],
                     "whole": r["a_ids"][0] if r.get("a_ids") and len(r["a_ids"]) == 1 else None}
            if link["kind"] == "reference" and r["a_count"] == 1 and r["b_count"] == 1 and not r.get("direct_count") \
                    and r["status"] in ("balanced", "close"):
                entry["kind"] = "Same ID"
                full_rows.append(entry)
            else:
                part_rows.append(entry)
    for i, g in enumerate(full_rows, 1):
        g["label"] = f"F{i:03d}"
    for i, g in enumerate(part_rows, 1):
        g["label"] = f"P{i:03d}"
    group_of: dict[str, dict] = {}
    for g in full_rows + part_rows:
        for m in g["members"]:
            group_of.setdefault(m["id"], g)

    def txn_status(t: dict) -> tuple[str, str, str, object]:
        """-> (status, where, detail, fill)"""
        tid = t["id"]
        if tid in oos_ids:
            return "Out of scope", "", ("Not compared: outside the dates every file covers, or a direction no other file contains "
                                       "(e.g. bank withdrawals)"), _FILL["closed"]
        g = group_of.get(tid)
        leg = legs.get(tid, [])
        if g is not None or leg:
            if leg and not any(x["ok"] for x in leg) and not (g is not None and g["result"] in ("Complete", "Close")):
                bad = next(x for x in leg if not x["ok"])
                return "Matched - group has a difference", (g or {}).get("label", "") or bad["key"], \
                    f"{bad['link']}: difference {bad['difference']:,.2f} (see 'Differences')", _FILL["diff"]
            if g is not None and g in full_rows:
                return "Matched - full", g["label"], g["kind"], _FILL["matched"]
            return "Matched - partial", (g or {}).get("label", ""), (g or {}).get("kind", "Reconciled by totals"), _FILL["partial"]
        e = exc_by_txn.get(tid)
        if e and e["status"] != "open":
            return e["status"].capitalize(), "", e.get("resolution") or "", _FILL["closed"]
        return "No counterpart", "", hint_of.get(tid, ""), _FILL["open"]

    wb = Workbook()
    used_names = {"summary", "to review", "differences", "full matches", "partial matches"}

    # ================= Summary =================
    ws = wb.active
    ws.title = "Summary"
    to_review = summary.get("to_review", summary.get("open_exceptions", 0))
    differences = summary.get("differences", 0)
    if not to_review and not differences:
        status, status_fill = "RECONCILED", _FILL["ok"]
    elif not to_review:
        status, status_fill = f"RECONCILED WITH DIFFERENCES - every item has a counterpart; {differences:,} group(s) differ (see 'Differences')", _FILL["warn"]
    else:
        status, status_fill = (f"REVIEW NEEDED - {to_review:,} item(s) with no counterpart (see 'To review'); "
                               f"{differences:,} group(s) differ (see 'Differences')"), _FILL["warn"]

    _put(ws, 1, 1, "Reconciliation report", font=_TITLE_FONT)
    _put(ws, 2, 1, name, font=Font(bold=True, size=12))
    info = [
        ("Status", status),
        ("Run at", _nice_time(summary.get("ran_at") or generated_for)),
        ("Amount tolerance", params.get("amount_tolerance")),
        ("Date tolerance (days)", params.get("date_tolerance_days")),
        ("Name similarity", params.get("vendor_threshold")),
        ("Totals tolerance (%)", params.get("totals_tolerance_pct", 0)),
        ("Matching engine", ("Rules + probabilistic (Splink), min probability " f"{params.get('min_probability')}")
         if params.get("engine") == "probabilistic" else "Rules"),
        ("Sign handling", "Ignore sign (absolute amounts)" if ignore_sign else "Signs must agree"),
        ("Dates compared", "Only the dates every file covers (rows outside are not compared)" if params.get("period_scope")
         else "All dates in every file"),
    ]
    r = 4
    for k, v in info:
        _put(ws, r, 1, k, font=_BOLD)
        cell = _put(ws, r, 2, v, fill=status_fill if k == "Status" else None)
        if k == "Status":
            cell.font = _BOLD
        r += 1
    for n_ in summary.get("notes") or []:
        _put(ws, r, 1, "Note", font=_BOLD)
        _put(ws, r, 2, n_, fill=_FILL["warn"])
        r += 1

    checks = summary.get("checks") or []
    if checks:
        r += 1
        _put(ws, r, 1, "Input file checks", font=_H2)
        r += 1
        for c in checks:
            _put(ws, r, 1, c["check"], font=_BOLD)
            _put(ws, r, 2, ("OK - " if c["status"] == "ok" else "CHECK - ") + c["detail"],
                 fill=_FILL["ok"] if c["status"] == "ok" else _FILL["warn"])
            r += 1

    if totals:
        r += 1
        _put(ws, r, 1, "What each comparison found", font=_H2)
        r += 1
        for link in totals:
            _put(ws, r, 1, link["title"], font=_BOLD)
            _put(ws, r, 2, _link_sentence(link))
            r += 1

    r += 1
    _put(ws, r, 1, "Coverage", font=_H2)
    r += 1
    compared = summary.get("total_transactions", 0)
    for k, v in [
        ("Transactions compared", f"{compared:,} (plus {summary.get('out_of_scope', 0):,} out of scope)"),
        ("Have a counterpart", f"{summary.get('with_counterpart', 0):,} ({summary.get('reconciled_rate', 0)}%)"),
        ("  of which fully reconciled", f"{summary.get('fully_reconciled', 0):,}"),
        ("  in a group with a difference", f"{summary.get('with_counterpart', 0) - summary.get('fully_reconciled', 0):,} (see 'Differences')"),
        ("No counterpart anywhere", f"{summary.get('no_counterpart', 0):,} (see 'To review')"),
        ("Full matches", f"{len(full_rows):,} group(s)"),
        ("Partial matches", f"{len(part_rows):,} group(s) - instalments, settlement batches, chunked or part payments"),
    ]:
        _put(ws, r, 1, k, font=_BOLD if not k.startswith("  ") else None)
        _put(ws, r, 2, v)
        r += 1
    by_kind = summary.get("differences_by_kind") or {}
    if by_kind:
        _put(ws, r, 1, "Groups that differ", font=_BOLD)
        _put(ws, r, 2, f"{differences:,} (see 'Differences')")
        r += 1
        for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1]):
            _put(ws, r, 1, f"  {k}")
            _put(ws, r, 2, f"{v:,}")
            r += 1

    r += 1
    _put(ws, r, 1, "Control totals by file", font=_H2)
    r += 1
    rows = []
    for s in sources:
        all_rows = [views[i] for i in views if views[i].get("source_id") == s["id"]]
        money_in = [t for t in all_rows if (t.get("amount") or 0) > 0]
        money_out = [t for t in all_rows if (t.get("amount") or 0) < 0]
        st = [txn_status(t)[0] for t in all_rows]
        rows.append([s["name"], s["type"], files.get(s["id"]) or "", s["record_count"],
                     len(money_in), round(sum(t["amount"] for t in money_in), 2),
                     len(money_out), round(sum(t["amount"] for t in money_out), 2),
                     sum(1 for x in st if x in ("Matched - full", "Matched - partial")),
                     sum(1 for x in st if x == "Matched - group has a difference"),
                     sum(1 for x in st if x == "No counterpart"), sum(1 for x in st if x == "Out of scope")])
    r = _table(ws, r, ["File", "Type", "File name", "Rows", "Money in #", "Money in total", "Money out #", "Money out total",
                       "Matched", "Matched, group differs", "No counterpart", "Out of scope"], rows, money_cols={5, 7})

    r += 1
    _put(ws, r, 1, "Sheets in this workbook", font=_H2)
    for text in ("To review - ONLY items with no counterpart in any file, with the closest candidate and hints.",
                 "Differences - matched groups whose totals differ: outstanding or overpaid deals, short or missing settlements.",
                 "Full matches - one item matched to one item (same ID, or same amount, date and name).",
                 "Partial matches - one item made of several: instalments of a deal, a settlement batch, a balance paid in chunks.",
                 "Totals sheets - every aggregate comparison in full. One sheet per file - every row and its status."):
        r += 1
        _put(ws, r, 1, text)
    _widths(ws, caps={1: 40, 2: 90, 3: 30})

    # ================= To review: no counterpart only =================
    ws = wb.create_sheet("To review")
    rows, fills = [], []
    for e in exceptions:
        t = e["transaction"]
        rows.append([t["source_name"], t["date"], t["reference"], t["vendor"], t["description"], t["amount"],
                     e["reason"], _line(e["suggested"][0]) if e["suggested"] else "", hint_of.get(t["id"], ""),
                     e["status"].capitalize(), e.get("resolution") or ""])
        fills.append(_FILL["open"] if e["status"] == "open" else _FILL["closed"])
    _table(ws, 1, ["File", "Date", "Reference", "Name", "Description", "Amount", "Why", "Closest candidate", "Hint", "Status", "Note"],
           rows, money_cols={5}, fills=fills, wrap_cols={6})
    _finish(ws, rows, caps={7: 60, 8: 50, 9: 60})

    # ================= Differences =================
    ws = wb.create_sheet("Differences")
    from .totals import difference_rows
    no_cp = {e["transaction"]["id"] for e in exceptions}
    rows, fills = [], []
    for link, x in difference_rows(totals, no_cp):     # same definition as the summary count
        rows.append([link["title"], x["key"], x["label"], x["a_count"], x["a_total"], x["b_count"], x["b_total"], x["difference"],
                     _meaning(link, x), x.get("basis", ""), x.get("hint", "")])
        fills.append(_link_fill(x["status"]))
    _table(ws, 1, ["Comparison", "Key", "Detail", "Items A", "Total A", "Items B", "Total B", "Difference", "What it means", "Basis", "Hint"],
           rows, money_cols={4, 6, 7}, fills=fills)
    _finish(ws, rows, caps={1: 44, 3: 40, 9: 60, 11: 60})

    # ================= Full matches =================
    ws = wb.create_sheet("Full matches")
    rows, fills, tops = [], [], []
    for gi, g in enumerate(full_rows):
        sums: dict[str, float] = {}
        for m in g["members"]:
            sums[m["source_id"]] = sums.get(m["source_id"], 0.0) + amount_for_sum(m)
        diff = round(max(sums.values()) - min(sums.values()), 2) if len(sums) > 1 else 0.0
        evidence = ", ".join(f"{k} {v:+.1f}" for k, v in (g.get("evidence") or {}).items())
        for mi, m in enumerate(g["members"]):
            rows.append([g["label"], g["kind"], round(g["confidence"], 3), m["source_name"], m["date"], m["reference"], m["vendor"],
                         m["description"], m["amount"], diff if mi == 0 else None, evidence if mi == 0 else None])
            fills.append(_FILL["matched"] if gi % 2 == 0 else _FILL["matched_alt"])
            tops.append(mi == 0)
    _table(ws, 1, ["Group", "Type", "Confidence", "File", "Date", "Reference", "Name", "Description", "Amount",
                   "Difference across files", "Evidence (match weights)"], rows, money_cols={8, 9}, fills=fills, tops=tops)
    _finish(ws, rows)

    # ================= Partial matches =================
    ws = wb.create_sheet("Partial matches")
    rows, fills, tops = [], [], []
    for gi, g in enumerate(part_rows):
        sums: dict[str, float] = {}
        for m in g["members"]:
            sums[m["source_id"]] = sums.get(m["source_id"], 0.0) + amount_for_sum(m)
        diff = g.get("difference", round(max(sums.values()) - min(sums.values()), 2) if len(sums) > 1 else 0.0)
        differs = g["result"] not in ("Complete", "Close")
        first_source = g["members"][0]["source_id"] if g["members"] else None
        for mi, m in enumerate(g["members"]):
            role = "Whole" if g.get("whole") == m["id"] else ("Part" if g.get("whole") else
                                                              ("Side 1" if m["source_id"] == first_source else "Side 2"))
            rows.append([g["label"], g["kind"], g["result"], round(g["confidence"], 2), g.get("support", ""), role, m["source_name"],
                         m["date"], m["reference"], m["vendor"], m["description"], m["amount"], diff if mi == 0 else None])
            fills.append(_FILL["diff"] if differs else (_FILL["partial"] if gi % 2 == 0 else _FILL["partial_alt"]))
            tops.append(mi == 0)
    _table(ws, 1, ["Group", "Kind", "Result", "Confidence", "Evidence", "Role", "File", "Date", "Reference", "Name", "Description",
                   "Amount", "Difference"], rows, money_cols={11, 12}, fills=fills, tops=tops)
    _finish(ws, rows)

    # ================= Totals sheets =================
    seen: dict[str, int] = {}
    for link in totals:
        base = _KIND_SHEET.get(link["kind"], "Totals")
        seen[base] = seen.get(base, 0) + 1
        ws = wb.create_sheet(_sheet_title(base if seen[base] == 1 else f"{base} {seen[base]}", used_names))
        _put(ws, 1, 1, link["title"], font=Font(bold=True, size=13))
        _put(ws, 2, 1, link["note"], wrap=True)
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=9)
        ws.row_dimensions[2].height = 62
        _put(ws, 3, 1, _link_sentence(link), font=_BOLD)
        has_prob = any("probability" in x for x in link["rows"])
        headers = [link["key_label"], "Detail", f"{link['a_source']} items", f"{link['a_source']} total",
                   f"{link['b_source']} items", f"{link['b_source']} total", "Difference", "Status", "What it means", "Basis", "Hint"]
        rows_ = [[x["key"], x["label"], x["a_count"], x["a_total"], x["b_count"], x["b_total"], x["difference"],
                  _status_label(link, x["status"]), _meaning(link, x), x.get("basis", ""), x.get("hint", "")]
                 + ([x.get("probability"), x.get("payment", ""), ", ".join(f"{k} {v}" for k, v in (x.get("evidence") or {}).items())]
                    if has_prob else []) for x in link["rows"]]
        if has_prob:
            headers += ["Match probability", "Payment", "Evidence"]
        _table(ws, 5, headers, rows_, money_cols={3, 5, 6}, fills=[_link_fill(x["status"]) for x in link["rows"]])
        ws.freeze_panes = "A6"
        if rows_:
            ws.auto_filter.ref = f"A5:{get_column_letter(len(headers))}{5 + len(rows_)}"
        _widths(ws, caps={1: 30, 2: 40, 9: 50, 11: 60, 14: 50})

    # ================= one sheet per file =================
    for s in sources:
        ws = wb.create_sheet(_sheet_title(s["name"], used_names))
        items = sorted((v for v in views.values() if v.get("source_id") == s["id"]),
                       key=lambda t: (t.get("date") or "", t.get("reference") or "", t["id"]))
        rows, fills = [], []
        for t in items:
            status_, where, detail, fill = txn_status(t)
            rows.append([t.get("date"), t.get("reference"), t.get("vendor"), t.get("description"), t.get("amount"), status_, where, detail])
            fills.append(fill)
        _table(ws, 1, ["Date", "Reference", "Name", "Description", "Amount", "Status", "Where", "Detail"], rows, money_cols={4},
               fills=fills)
        _finish(ws, rows, caps={7: 34, 8: 70})

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
