"""Excel reconciliation workbook.

``build_workbook`` turns a results dict (the shape returned by ``workflow.get_results``, which is also
what a history entry stores) into an ``.xlsx`` file:

* **Summary**    - status, settings, counts and a per-source control-total table
* **Matches**    - every matched group, one row per transaction, with the amount difference across sources
* **Exceptions** - everything that did not match, why, the closest candidate and how it was dealt with
* one sheet **per source** - that source's rows with a Status / Group / Match type column added
  (the "updated" version of the file you uploaded)
"""

from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_HEADER_FILL = PatternFill("solid", fgColor="3B4CCA")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_TITLE_FONT = Font(bold=True, size=16, color="1A1A2E")
_BOLD = Font(bold=True)
_FILL = {
    "matched": PatternFill("solid", fgColor="E3F4E6"),
    "matched_alt": PatternFill("solid", fgColor="F1FAF2"),
    "open": PatternFill("solid", fgColor="FDE7E7"),
    "closed": PatternFill("solid", fgColor="EEEEEE"),
    "ok": PatternFill("solid", fgColor="D4EDDA"),
    "warn": PatternFill("solid", fgColor="FFF3CD"),
}
_TOP = Border(top=Side(style="thin", color="999999"))
_MONEY = '#,##0.00;[Red]-#,##0.00'
_TYPE_LABEL = {"exact": "Exact", "fuzzy": "Fuzzy", "partial": "Partial (one-to-many)",
               "combination": "Combination (many-to-many)", "rule": "Rule"}
_EXC_LABEL = {"unmatched": "No counterpart", "amount_mismatch": "Amount differs",
              "date_mismatch": "Date too far apart", "vendor_mismatch": "Name differs"}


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


def build_workbook(results: dict, name: str = "Reconciliation", generated_for: str | None = None,
                   source_files: list[dict] | None = None) -> bytes:
    """Build the workbook and return the ``.xlsx`` bytes."""
    summary = results.get("summary", {})
    params = summary.get("params") or {}
    ignore_sign = bool(params.get("ignore_sign"))
    sources = results.get("sources", [])
    groups = results.get("match_groups", [])
    unmatched = results.get("unmatched", {})
    exceptions = results.get("exceptions", [])
    files = {f["id"]: f.get("file_name") for f in (source_files or [])}
    src_name = {s["id"]: s["name"] for s in sources}

    group_label = {g["id"]: f"G{i:03d}" for i, g in enumerate(groups, 1)}
    txn_group: dict[str, dict] = {}
    for g in groups:
        for m in g["members"]:
            txn_group[m["id"]] = {"label": group_label[g["id"]], "type": g["type"]}
    exc_by_txn = {e["transaction"]["id"]: e for e in exceptions}

    def amount_for_sum(t: dict) -> float:
        return abs(t["amount"] or 0.0) if ignore_sign else (t["amount"] or 0.0)

    wb = Workbook()

    # ---------------- Summary ----------------
    ws = wb.active
    ws.title = "Summary"
    open_n = summary.get("open_exceptions", 0)
    closed_n = summary.get("exceptions", 0) - open_n
    if open_n == 0:
        status = "RECONCILED" + (f" ({closed_n} item(s) resolved or dismissed manually)" if closed_n else "")
        status_fill = _FILL["ok"]
    else:
        status = f"REVIEW NEEDED - {open_n} open exception(s)"
        status_fill = _FILL["warn"]

    _put(ws, 1, 1, "Reconciliation report", font=_TITLE_FONT)
    _put(ws, 2, 1, name, font=Font(bold=True, size=12))
    info = [
        ("Status", status),
        ("Run at", _nice_time(summary.get("ran_at") or generated_for)),
        ("Amount tolerance", params.get("amount_tolerance")),
        ("Date tolerance (days)", params.get("date_tolerance_days")),
        ("Vendor similarity", params.get("vendor_threshold")),
        ("Sign handling", "Ignore sign (absolute amounts)" if ignore_sign else "Signs must agree"),
    ]
    r = 4
    for k, v in info:
        _put(ws, r, 1, k, font=_BOLD)
        cell = _put(ws, r, 2, v, fill=status_fill if k == "Status" else None)
        if k == "Status":
            cell.font = _BOLD
        r += 1

    r += 1
    _put(ws, r, 1, "Results", font=Font(bold=True, size=12))
    r += 1
    by_type = summary.get("groups_by_type") or {}
    result_rows = [
        ("Sources", summary.get("sources", len(sources))),
        ("Total transactions", summary.get("total_transactions", 0)),
        ("Matched transactions", summary.get("matched_transactions", 0)),
        ("Unmatched transactions", summary.get("unmatched_transactions", 0)),
        ("Match rate (%)", summary.get("match_rate", 0.0)),
        ("Match groups", summary.get("match_groups", len(groups))),
    ] + [(f"  {_TYPE_LABEL.get(t, t)} groups", n) for t, n in sorted(by_type.items())] + [
        ("Exceptions (total)", summary.get("exceptions", len(exceptions))),
        ("  Open", open_n),
        ("  Resolved / dismissed", closed_n),
    ]
    for k, v in result_rows:
        _put(ws, r, 1, k, font=_BOLD if not k.startswith("  ") else None)
        _put(ws, r, 2, v)
        r += 1

    r += 1
    _put(ws, r, 1, "Control totals by source", font=Font(bold=True, size=12))
    r += 1
    matched_by_src: dict[str, list[dict]] = {s["id"]: [] for s in sources}
    for g in groups:
        for m in g["members"]:
            matched_by_src.setdefault(m["source_id"], []).append(m)
    rows = []
    for s in sources:
        m_list, u_list = matched_by_src.get(s["id"], []), unmatched.get(s["id"], [])
        m_amt = round(sum(m["amount"] or 0 for m in m_list), 2)
        u_amt = round(sum(u["amount"] or 0 for u in u_list), 2)
        rows.append([s["name"], s["type"], files.get(s["id"]) or "", s["record_count"], round(m_amt + u_amt, 2),
                     len(m_list), m_amt, len(u_list), u_amt])
    r = _table(ws, r, ["Source", "Type", "File", "Records", "Total amount", "Matched #", "Matched amount",
                       "Unmatched #", "Unmatched amount"], rows, money_cols={4, 6, 8})

    r += 1
    _put(ws, r, 1, "Sheets in this workbook", font=Font(bold=True, size=12))
    for text in ("Matches - every matched group, with the amount difference across sources (should be ~0).",
                 "Exceptions - every item that did not match, why, the closest candidate and how it was handled.",
                 "One sheet per source - that source's rows with Status / Group / Match type columns added."):
        r += 1
        _put(ws, r, 1, text)
    _widths(ws, caps={1: 34, 2: 44, 3: 34})

    # ---------------- Matches ----------------
    ws = wb.create_sheet("Matches")
    rows, fills, tops = [], [], []
    for gi, g in enumerate(groups):
        sums: dict[str, float] = {}
        for m in g["members"]:
            sums[m["source_id"]] = sums.get(m["source_id"], 0.0) + amount_for_sum(m)
        diff = round(max(sums.values()) - min(sums.values()), 2) if len(sums) > 1 else 0.0
        for mi, m in enumerate(g["members"]):
            rows.append([group_label[g["id"]], _TYPE_LABEL.get(g["type"], g["type"]), round(g["confidence"], 3),
                         m["source_name"], m["date"], m["reference"], m["vendor"], m["description"], m["amount"],
                         diff if mi == 0 else None])
            fills.append(_FILL["matched"] if gi % 2 == 0 else _FILL["matched_alt"])
            tops.append(mi == 0)
    _table(ws, 1, ["Group", "Match type", "Confidence", "Source", "Date", "Reference", "Vendor", "Description",
                   "Amount", "Difference across sources"], rows, money_cols={8, 9}, fills=fills, tops=tops)
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    _widths(ws)

    # ---------------- Exceptions ----------------
    ws = wb.create_sheet("Exceptions")
    rows, fills = [], []
    for e in exceptions:
        t = e["transaction"]
        rows.append([t["source_name"], t["date"], t["reference"], t["vendor"], t["description"], t["amount"],
                     _EXC_LABEL.get(e["type"], e["type"]), e["reason"], _line(e["suggested"][0]) if e["suggested"] else "",
                     e["status"].capitalize(), e.get("resolution") or "", e.get("resolved_by") or "",
                     _nice_time(e.get("resolved_at"))])
        fills.append(_FILL["open"] if e["status"] == "open" else _FILL["closed"])
    _table(ws, 1, ["Source", "Date", "Reference", "Vendor", "Description", "Amount", "Issue", "Why",
                   "Closest candidate", "Status", "Resolution note", "Resolved by", "Resolved at"],
           rows, money_cols={5}, fills=fills, wrap_cols={7, 8})
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    _widths(ws, caps={8: 70, 9: 50})

    # ---------------- one sheet per source ----------------
    used = {"summary", "matches", "exceptions"}
    for s in sources:
        ws = wb.create_sheet(_sheet_title(s["name"], used))
        items = []
        for g in groups:
            for m in g["members"]:
                if m["source_id"] == s["id"]:
                    items.append((m, "Matched", txn_group[m["id"]]["label"], _TYPE_LABEL.get(g["type"], g["type"]), "", ""))
        for u in unmatched.get(s["id"], []):
            e = exc_by_txn.get(u["id"])
            if e is None:
                items.append((u, "Unmatched", "", "", "", ""))
            elif e["status"] == "open":
                items.append((u, "Unmatched - open", "", "", _EXC_LABEL.get(e["type"], e["type"]), ""))
            else:
                items.append((u, f"Unmatched - {e['status']}", "", "", _EXC_LABEL.get(e["type"], e["type"]),
                              e.get("resolution") or ""))
        items.sort(key=lambda x: (x[0]["date"] or "", x[0]["reference"] or "", x[0]["id"]))
        rows = [[t["date"], t["reference"], t["vendor"], t["description"], t["amount"], status_, grp, mtype, issue, note]
                for t, status_, grp, mtype, issue, note in items]
        fills = [_FILL["matched"] if i[1] == "Matched" else (_FILL["open"] if i[1] in ("Unmatched", "Unmatched - open")
                                                            else _FILL["closed"]) for i in items]
        _table(ws, 1, ["Date", "Reference", "Vendor", "Description", "Amount", "Status", "Group", "Match type",
                       "Issue", "Note"], rows, money_cols={4}, fills=fills)
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions
        _widths(ws)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
