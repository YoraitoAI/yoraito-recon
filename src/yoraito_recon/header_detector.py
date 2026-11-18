"""Multi-engine ensemble header-row detection for messy finance exports.

ADAPTED FROM the ``endgame`` repository's ``agent-runner/app/agent/header_detector.py`` (itself a vendored copy of
that project's ``agents/src/common/lib/header_detector.py``), vendored here rather than imported so that
yoraito-recon stays a self-contained package. There is no automated sync: if the original gains an engine or a
scoring fix, re-apply it here by hand.

WHAT IS THE SAME as the original: the content scorer (``multi_signal_scorer``) with its domain vocabulary and
preamble penalties, the DuckDB ``read_csv`` probe, the openpyxl structural engine (merged-cell preambles, defined
tables, frozen panes, bold/filled header rows) and the weighted-vote ensemble aggregator.

WHAT IS DIFFERENT:
  - No pandas / agate / petl engines (pandas is not a dependency of this project) and no LLM tie-break (this
    project's AI layer is optional and never decides). Uncertainty is reported through ``HeaderResult.confidence``
    so the UI can say "check the header row" instead.
  - The DuckDB probe reads column names from the cursor description (no DataFrame) and only cross-checks the best
    candidate rows from the other engines, so scanning 100+ preamble rows stays fast.
  - An extra *field-name engine* (supplied by the caller): a row that names both a date and an amount / money-in /
    money-out column is, for a reconciliation tool, almost certainly the header. It gets the heaviest weight.
  - The banking vocabulary also knows "withdrawl", "deposit", "amt", "narrative", "settlement", "payout", "utr" ...
  - The scan window is 120 rows (bank statements can carry 30+ lines of account details above the table).

Engines
-------
1. ``multi_signal_scorer``   content / type / vocabulary heuristics on every candidate row
2. ``field_engine``          caller-supplied: does the row name a date and an amount column?
3. ``duckdb_probe``          DuckDB's own CSV reader at skip=N (CSV only)
4. ``openpyxl_structural``   merged cells, tables, frozen panes, bold/fill (xlsx only)

A single clever heuristic is not a substitute for several genuinely different signals agreeing.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

MAX_SCAN = 120
_TIE_MARGIN = 1.5            # top-2 closer than this => low confidence
_XLSX_STRUCTURAL_LIMIT = 25 * 1024 * 1024   # skip the (non read-only) structural engine on very large files

# ---------------------------------------------------------------------------
# Domain vocabulary
# ---------------------------------------------------------------------------

HEADER_VOCAB: set[str] = {
    # general
    "id", "name", "date", "amount", "amt", "total", "subtotal", "discount", "tax", "fee", "price", "quantity", "qty",
    "rate", "balance", "credit", "debit", "notes", "note", "comment", "description", "value", "score", "rank", "type",
    "status", "method", "category", "source", "target", "currency", "unit", "count", "sum",
    # accounting / QuickBooks
    "account", "accounts", "vendor", "customer", "invoice", "bill", "payment", "deposit", "journal", "entry", "memo",
    "class", "location", "department", "transaction", "number", "ref", "reference", "posting", "cleared", "reconciled",
    "split", "adjustment", "beginning", "ending", "opening", "closing", "net", "gross",
    # banking (US + Indian-banking exports)
    "withdrawal", "withdrawl", "withdraw", "check", "cheque", "ach", "wire", "routing", "bank", "particulars",
    "narration", "narrative", "voucher", "details", "utr", "neft", "imps", "upi", "dr", "cr", "txn",
    # payments / bookings
    "settlement", "settled", "payout", "booking", "deal", "order", "paid", "link", "event",
    # people / payroll
    "employee", "payroll", "hours", "salary", "wage", "commission", "first", "last", "email", "phone", "company",
    # inventory
    "sku", "product", "item", "inventory", "cost", "asset", "liability", "equity", "revenue", "expense", "income",
    # contact
    "address", "city", "state", "zip", "country",
    # generic time
    "created", "updated", "modified", "from", "to", "start", "end", "period",
}

# Tokens that scream "preamble / metadata", not a header row.
PREAMBLE_TOKENS: set[str] = {
    "report", "generated", "downloaded", "printed", "as of", "asof", "prepared", "period", "range", "page",
    "to update", "dashboard", "title", "subtotal", "total", "account details", "general details",
}


# ---------------------------------------------------------------------------
# Cell-level helpers
# ---------------------------------------------------------------------------

def _normalize_token(s: Any) -> str:
    s = str(s).strip().lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_DATE_FORMATS = (
    "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y",
    "%d-%m-%Y", "%m/%d/%Y %H:%M", "%Y/%m/%d", "%d-%b-%Y", "%d-%b-%y", "%b %d, %Y", "%d %b %Y", "%d/%m/%Y %H:%M",
)


def _is_nan(v: Any) -> bool:
    return isinstance(v, float) and math.isnan(v)


def _classify_cell(v: Any) -> str:
    """'string' | 'numeric' | 'datetime' | 'bool' | 'empty'"""
    if v is None or _is_nan(v):
        return "empty"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "numeric"
    if isinstance(v, datetime):
        return "datetime"
    s = str(v).strip()
    if not s or s.lower() in ("nan", "none", "null"):
        return "empty"
    try:
        float(s.replace(",", "").replace("$", "").replace("%", "").strip())
        return "numeric"
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            datetime.strptime(s, fmt)
            return "datetime"
        except ValueError:
            continue
    return "string"


# ---------------------------------------------------------------------------
# Engine 1: multi-signal content scorer
# ---------------------------------------------------------------------------

def multi_signal_scorer(values: tuple, total_cols: int = 0) -> float:
    """Score a single row's likelihood of being the header row.

    Combines: string-only check, uniqueness, vocabulary match, preamble penalty, length consistency.
    """
    non_null = [v for v in values if v is not None and not _is_nan(v) and str(v).strip() not in ("", "nan", "None", "null")]
    if len(non_null) < 2:
        return -1.0
    n = len(non_null)
    score = 0.0

    # Signal 1: string-only is a strong positive; numeric/date cells mean a data row
    cats = [_classify_cell(v) for v in non_null]
    str_count = sum(1 for c in cats if c == "string")
    if str_count == n:
        score += 5.0
    elif str_count >= n * 0.8:
        score += 2.0
    else:
        score -= 6.0 * ((n - str_count) / n)

    # Signal 2: uniqueness within the row (repeated values are data, not headers)
    norm_values = [v for v in (_normalize_token(x) for x in non_null) if v]
    if norm_values and len(set(norm_values)) == len(norm_values):
        score += 3.0
    elif norm_values:
        score -= 4.0 * (len(norm_values) - len(set(norm_values)))

    # Signal 3: vocabulary match
    vocab_hits = real = 0
    for v in non_null:
        tok = _normalize_token(v)
        if not tok or tok.startswith("unnamed") or tok in ("nan", "none"):
            continue
        real += 1
        if tok in HEADER_VOCAB or any(p in HEADER_VOCAB for p in tok.split()):
            vocab_hits += 1
    if real == 0:
        return -5.0
    score += 8.0 * (vocab_hits / real)
    unnamed_ratio = (n - real) / n
    if unnamed_ratio > 0.3:
        score -= 5.0 * unnamed_ratio

    # Signal 4: preamble tokens
    preamble_hits = 0.0
    for v in non_null:
        tok = _normalize_token(v)
        if not tok:
            continue
        if tok in PREAMBLE_TOKENS:
            preamble_hits += 1
        elif any(p in tok for p in PREAMBLE_TOKENS):
            preamble_hits += 0.5
    if preamble_hits > 0:
        score -= 4.0 * min(preamble_hits / n, 1.0)

    # Signal 5/6: headers are short, prose titles are long
    lengths = [len(str(v).strip()) for v in non_null]
    if max(lengths) > 80:
        score -= 3.0
    if max(lengths) <= 40:
        score += 1.0
    if all(0 < len(str(v).strip()) <= 40 and not any(c in str(v) for c in (",", ";", "  ")) for v in non_null):
        score += 1.5
    return score


# ---------------------------------------------------------------------------
# Engine 2: field-name engine (caller supplies what a "field name" is)
# ---------------------------------------------------------------------------

def field_engine(rows: list[list[Any]], field_scorer: Callable[[list[str]], dict[str, str]]) -> list[tuple[int, float]]:
    """A row that names a date AND an amount (or money-in/out) column is almost certainly the header."""
    scored = []
    for i, row in enumerate(rows):
        labels = [str(c).strip() for c in row if c is not None and not _is_nan(c) and str(c).strip()]
        if len(labels) < 2 or any(_classify_cell(c) != "string" for c in labels):
            scored.append((i, -1.0))
            continue
        found = field_scorer(labels)
        if "date" in found and any(k in found for k in ("amount", "money_out", "money_in")):
            scored.append((i, 10.0 + 0.2 * len(found)))
        elif len(found) >= 3:
            scored.append((i, 3.0))
        elif len(found) == 2:
            scored.append((i, 1.0))
        else:
            scored.append((i, -1.0))
    return scored


# ---------------------------------------------------------------------------
# Engine 3: DuckDB read_csv probe (CSV only)
# ---------------------------------------------------------------------------

def duckdb_probe(path: str, candidate_rows: list[int]) -> list[tuple[int, float]]:
    """Let DuckDB's own CSV reader parse the file at skip=N and score the column names it infers."""
    try:
        import duckdb
    except ImportError:
        return []
    scored: list[tuple[int, float]] = []
    conn = duckdb.connect()
    try:
        for skip in candidate_rows:
            try:
                cur = conn.execute(
                    "SELECT * FROM read_csv(?, header=true, skip=?, sample_size=20, all_varchar=true, "
                    "null_padding=true, ignore_errors=true) LIMIT 0", [path, skip])
                names = [d[0] for d in cur.description]
            except Exception:
                continue
            if len(names) < 2:
                continue
            scored.append((skip, multi_signal_scorer(tuple(names), len(names)) + min(len(names) / 10.0, 2.0)))
    finally:
        conn.close()
    return scored


# ---------------------------------------------------------------------------
# Engine 4: openpyxl structural (xlsx only)
# ---------------------------------------------------------------------------

def openpyxl_structural(path: str, sheet_name: str | None, rows: list[list[Any]]) -> list[tuple[int, float]]:
    """Header row from an Excel file's STRUCTURE: merged-cell preamble rows (-100), defined tables (+50),
    frozen panes (+10), bold (+2) and filled (+2) cells, fused with the content score."""
    try:
        if Path(path).stat().st_size > _XLSX_STRUCTURAL_LIMIT:
            return []
        from openpyxl import load_workbook
        from openpyxl.utils import range_boundaries
        wb = load_workbook(path, data_only=True)
    except Exception:
        return []
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        total_cols = max(ws.max_column or 1, 1)
        preamble_rows: set[int] = set()
        for mc in ws.merged_cells.ranges:
            if (mc.max_col - mc.min_col + 1) > total_cols * 0.5 and (mc.max_row - mc.min_row + 1) <= 3:
                preamble_rows.update(range(mc.min_row, mc.max_row + 1))
        frozen_row = None
        if ws.freeze_panes:
            try:
                min_row = range_boundaries(ws.freeze_panes)[1]
                frozen_row = int(min_row) - 1 if min_row > 1 else None
            except Exception:
                pass
        table_row = None
        for tbl in dict(ws.tables).values():
            if tbl.headerRowCount and tbl.ref:
                try:
                    table_row = int(range_boundaries(tbl.ref)[1])
                    break
                except Exception:
                    pass
        scored = []
        for i, row in enumerate(rows):
            r1 = i + 1
            base = multi_signal_scorer(tuple(row), total_cols)
            if r1 in preamble_rows:
                base -= 100.0
            if table_row is not None and r1 == table_row:
                base += 50.0
            if frozen_row is not None and r1 == frozen_row:
                base += 10.0
            try:
                cells = ws[r1]
                if any(c.font and c.font.bold for c in cells):
                    base += 2.0
                if any(c.fill and c.fill.fgColor and getattr(c.fill.fgColor, "rgb", None) not in (None, "00000000", "FFFFFFFF")
                       for c in cells):
                    base += 2.0
            except Exception:
                pass
            scored.append((i, base))
        return scored
    except Exception:
        return []
    finally:
        wb.close()


# ---------------------------------------------------------------------------
# Ensemble
# ---------------------------------------------------------------------------

def _aggregate(engine_results: list[list[tuple[int, float]]], weights: list[float]) -> list[tuple[int, float]]:
    """Each engine's top row casts a weighted vote; ties prefer the earlier row (headers sit at the top)."""
    votes: dict[int, float] = {}
    for engine, weight in zip(engine_results, weights):
        if not engine:
            continue
        row, score = max(engine, key=lambda x: (x[1], -x[0]))
        votes[row] = votes.get(row, 0.0) + score * weight
    return sorted(votes.items(), key=lambda x: (x[1], -x[0]), reverse=True)


@dataclass
class HeaderResult:
    row: int                                   # 0-based index of the header row
    confidence: str                            # 'high' | 'low'
    score: float = 0.0
    votes: dict[str, int] = field(default_factory=dict)   # engine -> the row it picked


def detect_header_row(grid: list[list[Any]], field_scorer: Callable[[list[str]], dict[str, str]],
                      csv_path: str | None = None, xlsx_path: str | None = None,
                      sheet_name: str | None = None, max_scan: int = MAX_SCAN) -> HeaderResult:
    """0-based header row index of a table that may sit below a preamble (account details, report titles).

    ``grid`` is the file as rows of cells. ``field_scorer`` maps header labels to known fields (the caller's
    ``detect_columns``). Pass ``csv_path`` / ``xlsx_path`` to enable the DuckDB / structural engines.
    """
    rows = [list(r) for r in grid[:max_scan]]
    first_non_empty = next((i for i, r in enumerate(rows) if any(c is not None and str(c).strip() for c in r)), 0)
    if not rows:
        return HeaderResult(0, "low")

    e1 = [(i, multi_signal_scorer(tuple(r), len(r))) for i, r in enumerate(rows)]
    e2 = field_engine(rows, field_scorer)
    engines: dict[str, list[tuple[int, float]]] = {"content": e1, "fields": e2}
    weights = {"content": 1.5, "fields": 2.5, "duckdb": 1.2, "structural": 1.5}

    # cross-check the most plausible rows with the independent engines
    top = sorted({i for i, _ in sorted(e1, key=lambda x: -x[1])[:6]} | {i for i, s in e2 if s > 1.0})[:10]
    if csv_path:
        engines["duckdb"] = duckdb_probe(csv_path, top or [first_non_empty])
    if xlsx_path:
        engines["structural"] = openpyxl_structural(xlsx_path, sheet_name, rows)

    names = list(engines)
    aggregated = _aggregate([engines[n] for n in names], [weights[n] for n in names])
    votes = {n: max(engines[n], key=lambda x: (x[1], -x[0]))[0] for n in names if engines[n]}
    if not aggregated or aggregated[0][1] <= 0:
        return HeaderResult(first_non_empty, "low", votes=votes)
    best, best_score = aggregated[0]
    second = aggregated[1][1] if len(aggregated) > 1 else -1e9
    confident = (best_score - second) >= _TIE_MARGIN or len(set(votes.values())) == 1
    return HeaderResult(best, "high" if confident else "low", best_score, votes)
