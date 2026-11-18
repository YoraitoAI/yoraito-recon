"""Integrity checks on the input files themselves - the questions a reviewer asks before trusting a reconciliation.

* **Statement tie-out** - for a file with a running balance column (a bank statement): opening balance + every row's
  money in/out must equal the closing balance, day by day. If it does, no row is missing or misread.
* **Duplicate rows** - a row identical to another in every column.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from .matching import _ordinal


def _num(v) -> Decimal | None:
    s = re.sub(r"[^0-9.\-]", "", str(v or ""))
    if not s or s in ("-", "."):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _order(t: dict) -> int:
    m = re.search(r"_(\d+)$", t["id"])
    return int(m.group(1)) if m else 0


def statement_tie_out(name: str, rows: list[dict]) -> dict | None:
    """Running-balance check for one file, or None when the file has no balance column."""
    if len(rows) < 2:
        return None
    columns = [k for k in (rows[0].get("raw_data") or {}) if "balance" in k.lower()]
    column = next((c for c in columns if sum(1 for r in rows if _num((r.get("raw_data") or {}).get(c)) is not None) >= 0.9 * len(rows)), None)
    if column is None:
        return None
    ordered = sorted(rows, key=_order)
    first, last = _ordinal(ordered[0]["date"]), _ordinal(ordered[-1]["date"])
    if first is None or last is None:
        return None
    if first > last:                                   # newest first
        ordered = ordered[::-1]
    bal = [_num(r["raw_data"][column]) for r in ordered]
    move = [Decimal(str(r["amount"])) for r in ordered]
    opening = bal[0] - move[0]
    closing = opening + sum(move)
    diff = closing - bal[-1]
    # day by day: the balance after each day must be one of that day's balances (rows within a day can be in any order)
    days: dict[int, list[int]] = defaultdict(list)
    for i, r in enumerate(ordered):
        days[_ordinal(r["date"]) or 0].append(i)
    running, bad_days = opening, 0
    for day in sorted(days):
        running += sum(move[i] for i in days[day])
        if running not in {bal[i] for i in days[day]}:
            bad_days += 1
    ok = diff == 0 and bad_days == 0
    detail = (f"opening {opening:,.2f} + {len(rows):,} rows ({sum(move):+,.2f}) = {closing:,.2f}; the statement shows "
              f"{bal[-1]:,.2f}" + (" - ties out to the cent, every day" if ok else
                                   f" - difference {diff:,.2f}, {bad_days} day(s) do not tie out (rows missing or misread?)"))
    return {"check": f"'{name}' running balance", "status": "ok" if ok else "warn", "detail": detail}


def duplicate_rows(name: str, rows: list[dict]) -> dict | None:
    keys = Counter(tuple(sorted((k, str(v)) for k, v in (r.get("raw_data") or {}).items())) for r in rows)
    dups = sum(c - 1 for c in keys.values() if c > 1)
    if not dups:
        return {"check": f"'{name}' duplicate rows", "status": "ok", "detail": "no row appears twice (every column identical)"}
    return {"check": f"'{name}' duplicate rows", "status": "warn",
            "detail": f"{dups} row(s) are identical to an earlier row in every column - entered twice?"}


def run_checks(sources: list[dict], rows_by_source: list[list[dict]]) -> list[dict]:
    out = []
    for s, rows in zip(sources, rows_by_source):
        for check in (statement_tie_out(s["name"], rows), duplicate_rows(s["name"], rows)):
            if check:
                out.append(check)
    return out
