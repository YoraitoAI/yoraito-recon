"""Excel reconciliation workbook.

``build_workbook`` turns a results dict (the shape returned by ``workflow.get_results``, which is also what a history
entry stores) into an ``.xlsx`` file. Each sheet answers one question:

* **Summary**         - did it reconcile? what each comparison found, what needs attention, control totals per file
* **To review**       - the short action list: totals that differ, and the few transactions nothing explains
* **Full matches**    - one item = one item (same ID, or same amount/date/name): exact, fuzzy and probabilistic matches
* **Partial matches** - one item = the sum of several (or several = several), with how much to trust each
* **Totals - ...**    - one sheet per aggregate comparison: by ID, by settlement batch, direct payments
* one sheet **per file** - every row of that file with its status (matched, explained by a total, out of scope, to review)
"""

from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .totals import ATTENTION, covered_ids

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
    "check": PatternFill("solid", fgColor="FFF0C2"),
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
_FULL_TYPES = ("exact", "fuzzy", "probabilistic")
_LOW_CONFIDENCE = 0.6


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
    return {"balanced": "Balanced", "close": "Close (small difference)", "a_higher": f"{a} higher", "b_higher": f"{b} higher",
            "only_a": f"Only in {a}", "only_b": f"Only in {b}"}[status]


def _link_fill(status: str):
    return {"balanced": _FILL["matched"], "close": _FILL["close"], "a_higher": _FILL["warn"], "b_higher": _FILL["warn"],
            "only_a": _FILL["open"], "only_b": _FILL["closed"]}[status]


def _link_sentence(link: dict) -> str:
    sm, a, b = link["summary"], link["a_source"], link["b_source"]
    rows = link["rows"]
    if link["kind"] == "residual":
        return (f"{sm['rows']:,} outstanding balance(s) on '{a}' were paid directly into '{b}' "
                f"({sm['a_total']:,.2f} in total). Same amount and the name supports it.")
    higher_a = sum(r["difference"] for r in rows if r["status"] == "a_higher")
    higher_b = -sum(r["difference"] for r in rows if r["status"] == "b_higher")
    parts = [f"{sm['balanced']:,} balanced"]
    if sm["close"]:
        parts.append(f"{sm['close']:,} close (small difference)")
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
    covered = covered_ids(totals)

    full_groups = [g for g in groups if g["type"] in _FULL_TYPES]
    partial_groups = [g for g in groups if g["type"] not in _FULL_TYPES]
    label = {g["id"]: f"F{i:03d}" for i, g in enumerate(full_groups, 1)}
    label.update({g["id"]: f"P{i:03d}" for i, g in enumerate(partial_groups, 1)})
    txn_group: dict[str, tuple[dict, str]] = {m["id"]: (g, label[g["id"]]) for g in groups for m in g["members"]}
    exc_by_txn = {e["transaction"]["id"]: e for e in exceptions}
    oos_ids = {t["id"] for rows in out_of_scope.values() for t in rows}

    def amount_for_sum(t: dict) -> float:
        return abs(t["amount"] or 0.0) if ignore_sign else (t["amount"] or 0.0)

    def txn_status(t: dict) -> tuple[str, str, str, object]:
        """-> (status, where, detail, fill) for one transaction."""
        tid = t["id"]
        if tid in txn_group:
            g, lab = txn_group[tid]
            if g["type"] in _FULL_TYPES:
                return "Matched - full", lab, _TYPE_LABEL.get(g["type"], g["type"]), _FILL["matched"]
            check = g["confidence"] < _LOW_CONFIDENCE
            return ("Matched - partial (check)" if check else "Matched - partial"), lab, \
                _SUPPORT_LABEL.get((g.get("criteria") or {}).get("support", ""), ""), _FILL["check"] if check else _FILL["partial"]
        if tid in oos_ids:
            return "Out of scope", "", "Direction that no other file contains (e.g. bank withdrawals): not compared", _FILL["closed"]
        c = covered.get(tid)
        e = exc_by_txn.get(tid)
        if c and c["ok"]:
            return "Explained by totals", c["key"], c["link"], _FILL["ok"]
        if c:
            return "In a total with a difference", c["key"], f"{c['link']} - see 'To review'", _FILL["warn"]
        if e:
            if e["status"] == "open":
                return "To review", "", f"{_EXC_LABEL.get(e['type'], e['type'])}: {e['reason']}", _FILL["open"]
            return e["status"].capitalize(), "", e.get("resolution") or "", _FILL["closed"]
        return "Unmatched", "", "", _FILL["open"]

    wb = Workbook()
    used_names = {"summary", "to review", "full matches", "partial matches"}

    # ---------------- Summary ----------------
    ws = wb.active
    ws.title = "Summary"
    to_review = summary.get("to_review", summary.get("open_exceptions", 0))
    if to_review == 0:
        status, status_fill = "RECONCILED", _FILL["ok"]
    else:
        status, status_fill = f"REVIEW NEEDED - {to_review:,} item(s) to check (see the 'To review' sheet)", _FILL["warn"]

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

    if totals:
        r += 1
        _put(ws, r, 1, "What reconciled (totals)", font=_H2)
        r += 1
        used_kind: dict[str, int] = {}
        for link in totals:
            used_kind[link["kind"]] = used_kind.get(link["kind"], 0) + 1
        for link in totals:
            _put(ws, r, 1, link["title"], font=_BOLD)
            _put(ws, r, 2, _link_sentence(link))
            r += 1

    r += 1
    _put(ws, r, 1, "Transaction matching", font=_H2)
    r += 1
    full_txns = sum(len(g["members"]) for g in full_groups)
    part_txns = sum(len(g["members"]) for g in partial_groups)
    low = sum(1 for g in partial_groups if g["confidence"] < _LOW_CONFIDENCE)
    for k, v in [
        ("Full matches", f"{len(full_groups):,} group(s), {full_txns:,} transaction(s)"),
        ("Partial matches", f"{len(partial_groups):,} group(s), {part_txns:,} transaction(s)"
         + (f" - {low:,} to check: amounts and dates only, no shared ID or name" if low else "")),
        ("Explained by totals", f"{summary.get('covered_by_totals', 0):,} transaction(s)"),
        ("Out of scope", f"{summary.get('out_of_scope', 0):,} transaction(s) (a direction no other file contains)"),
        ("Transactions compared", f"{summary.get('total_transactions', 0):,}"),
        ("To review", f"{to_review:,} ({summary.get('open_exceptions', 0):,} transaction(s) + {summary.get('totals_attention', 0):,} total(s))"),
    ]:
        _put(ws, r, 1, k, font=_BOLD)
        _put(ws, r, 2, v)
        r += 1

    r += 1
    _put(ws, r, 1, "Control totals by file", font=_H2)
    r += 1
    rows = []
    for s in sources:
        all_rows = [m for g in groups for m in g["members"] if m["source_id"] == s["id"]] \
            + list(unmatched.get(s["id"], [])) + list(out_of_scope.get(s["id"], []))
        money_in = [t for t in all_rows if (t["amount"] or 0) > 0]
        money_out = [t for t in all_rows if (t["amount"] or 0) < 0]
        statuses = [txn_status(t)[0] for t in all_rows]
        rows.append([s["name"], s["type"], files.get(s["id"]) or "", s["record_count"],
                     len(money_in), round(sum(t["amount"] for t in money_in), 2),
                     len(money_out), round(sum(t["amount"] for t in money_out), 2),
                     sum(1 for x in statuses if x.startswith("Matched")), sum(1 for x in statuses if x == "Explained by totals"),
                     sum(1 for x in statuses if x == "Out of scope"),
                     sum(1 for x in statuses if x in ("To review", "Unmatched", "In a total with a difference"))])
    r = _table(ws, r, ["File", "Type", "File name", "Rows", "Money in #", "Money in total", "Money out #", "Money out total",
                       "Matched", "Explained by totals", "Out of scope", "To review"], rows, money_cols={5, 7})

    r += 1
    _put(ws, r, 1, "Sheets in this workbook", font=_H2)
    for text in ("To review - the action list: totals that differ (outstanding deals, short settlements, unexplained credits) and the few "
                 "transactions nothing explains.",
                 "Full matches - one item matched to one item (same ID, or same amount/date/name).",
                 "Partial matches - one item equal to the sum of several, or several to several. 'Check' = only amounts and dates agree.",
                 "Totals sheets - items grouped by ID or by settlement batch and compared by TOTAL, with the difference per row.",
                 "One sheet per file - every row of that file and its status."):
        r += 1
        _put(ws, r, 1, text)
    _widths(ws, caps={1: 36, 2: 70, 3: 30})

    # ---------------- To review ----------------
    ws = wb.create_sheet("To review")
    rows, fills = [], []
    for link in totals:
        attention = [x for x in link["rows"] if x["status"] in ATTENTION]
        for x in sorted(attention, key=lambda x: (x["status"] == "only_b", -abs(x["difference"]))):
            st = x["status"]
            rows.append(["Total", link["title"], x["key"], x["label"], "", x["difference"] if st in ("a_higher", "b_higher") else (
                         x["a_total"] if st == "only_a" else x["b_total"]), _status_label(link, st),
                         f"{link['a_source']}: {x['a_count']:,} item(s), {x['a_total']:,.2f}  |  {link['b_source']}: {x['b_count']:,} item(s), "
                         f"{x['b_total']:,.2f}", _line_item(x["b_items"][0]) if (x["b_items"] and st != "only_b") else "", "Open", ""])
            fills.append(_link_fill(st) if st != "only_b" else _FILL["closed"])
    for e in exceptions:
        t = e["transaction"]
        rows.append(["Transaction", t["source_name"], t["reference"], t["vendor"], t["date"], t["amount"],
                     _EXC_LABEL.get(e["type"], e["type"]), e["reason"], _line(e["suggested"][0]) if e["suggested"] else "",
                     e["status"].capitalize(), e.get("resolution") or ""])
        fills.append(_FILL["open"] if e["status"] == "open" else _FILL["closed"])
    _table(ws, 1, ["Kind", "File / comparison", "Reference / key", "Name / detail", "Date", "Amount / difference", "Issue", "Why",
                   "Closest candidate", "Status", "Note"], rows, money_cols={5}, fills=fills, wrap_cols={7})
    _finish(ws, rows, caps={2: 40, 7: 36, 8: 70, 9: 50})

    # ---------------- Full matches ----------------
    ws = wb.create_sheet("Full matches")
    rows, fills, tops = [], [], []
    for gi, g in enumerate(full_groups):
        sums: dict[str, float] = {}
        for m in g["members"]:
            sums[m["source_id"]] = sums.get(m["source_id"], 0.0) + amount_for_sum(m)
        diff = round(max(sums.values()) - min(sums.values()), 2) if len(sums) > 1 else 0.0
        evidence = ", ".join(f"{k} {v:+.1f}" for k, v in (g.get("criteria", {}).get("evidence") or {}).items())
        for mi, m in enumerate(g["members"]):
            rows.append([label[g["id"]], _TYPE_LABEL.get(g["type"], g["type"]), round(g["confidence"], 3), m["source_name"],
                         m["date"], m["reference"], m["vendor"], m["description"], m["amount"],
                         diff if mi == 0 else None, evidence if mi == 0 else None])
            fills.append(_FILL["matched"] if gi % 2 == 0 else _FILL["matched_alt"])
            tops.append(mi == 0)
    _table(ws, 1, ["Group", "Type", "Confidence", "File", "Date", "Reference", "Name", "Description", "Amount",
                   "Difference across files", "Evidence (match weights)"], rows, money_cols={8, 9}, fills=fills, tops=tops)
    _finish(ws, rows)

    # ---------------- Partial matches ----------------
    ws = wb.create_sheet("Partial matches")
    rows, fills, tops = [], [], []
    ordered = sorted(partial_groups, key=lambda g: (g["confidence"] >= _LOW_CONFIDENCE, label[g["id"]]))   # 'check' groups first
    for gi, g in enumerate(ordered):
        sums: dict[str, float] = {}
        for m in g["members"]:
            sums[m["source_id"]] = sums.get(m["source_id"], 0.0) + amount_for_sum(m)
        diff = round(max(sums.values()) - min(sums.values()), 2) if len(sums) > 1 else 0.0
        check = g["confidence"] < _LOW_CONFIDENCE
        support = _SUPPORT_LABEL.get((g.get("criteria") or {}).get("support", ""), "")
        first_source = g["members"][0]["source_id"]
        for mi, m in enumerate(g["members"]):
            if g["type"] == "partial":
                role = "Whole" if mi == 0 else "Part"
            else:
                role = "Side 1" if m["source_id"] == first_source else "Side 2"
            rows.append([label[g["id"]], "One-to-many" if g["type"] == "partial" else "Many-to-many", round(g["confidence"], 2),
                         "CHECK" if check else "", support, role, m["source_name"], m["date"], m["reference"], m["vendor"],
                         m["description"], m["amount"], diff if mi == 0 else None])
            fills.append(_FILL["check"] if check else (_FILL["partial"] if gi % 2 == 0 else _FILL["partial_alt"]))
            tops.append(mi == 0)
    _table(ws, 1, ["Group", "Kind", "Confidence", "Check?", "Support", "Role", "File", "Date", "Reference", "Name", "Description",
                   "Amount", "Difference across files"], rows, money_cols={11, 12}, fills=fills, tops=tops)
    _finish(ws, rows)

    # ---------------- Totals sheets ----------------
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
                   f"{link['b_source']} items", f"{link['b_source']} total", "Difference", "Status"]
        rows_ = [[x["key"], x["label"], x["a_count"], x["a_total"], x["b_count"], x["b_total"], x["difference"],
                  _status_label(link, x["status"])] + ([x.get("probability"), ", ".join(f"{k} {v}" for k, v in (x.get("evidence") or {}).items())]
                                                       if has_prob else []) for x in link["rows"]]
        if has_prob:
            headers += ["Match probability", "Evidence (match weights)"]
        _table(ws, 5, headers, rows_, money_cols={3, 5, 6}, fills=[_link_fill(x["status"]) for x in link["rows"]])
        ws.freeze_panes = "A6"
        if rows_:
            ws.auto_filter.ref = f"A5:{get_column_letter(len(headers))}{5 + len(rows_)}"
        _widths(ws, caps={1: 30, 2: 40, 10: 60})

    # ---------------- one sheet per file ----------------
    for s in sources:
        ws = wb.create_sheet(_sheet_title(s["name"], used_names))
        items = [m for g in groups for m in g["members"] if m["source_id"] == s["id"]] + list(unmatched.get(s["id"], [])) \
            + list(out_of_scope.get(s["id"], []))
        items.sort(key=lambda t: (t["date"] or "", t["reference"] or "", t["id"]))
        rows, fills = [], []
        for t in items:
            status_, where, detail, fill = txn_status(t)
            rows.append([t["date"], t["reference"], t["vendor"], t["description"], t["amount"], status_, where, detail])
            fills.append(fill)
        _table(ws, 1, ["Date", "Reference", "Name", "Description", "Amount", "Status", "Where", "Detail"], rows, money_cols={4},
               fills=fills)
        _finish(ws, rows, caps={7: 34, 8: 70})

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _line_item(i: dict) -> str:
    return " | ".join(x for x in (i.get("date"), f"{i['amount']:,.2f}" if i.get("amount") is not None else "", i.get("reference"),
                                  i.get("note")) if x)
