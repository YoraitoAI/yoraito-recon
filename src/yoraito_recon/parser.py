"""Data ingestion and column auto-detection for yoraito-recon.

CSV, Excel (.xlsx / legacy .xls) and text-based PDF tables are all reduced to the same table shape (headers + row dicts) by
``read_table`` and then converted to ``Transaction`` objects by one shared function, so every format gets
identical date/amount handling. Real-world exports are messy, so the reader copes with:

* account-detail blocks above the table (bank statements) - the header row is found by content;
* separate Withdrawal / Deposit (or Debit / Credit) columns;
* footer rows ("Opening Balance", totals) - rows with neither a date nor an amount are skipped;
* several candidate columns (booking date vs entry date, Payment ID vs Deal ID) - the best-known name wins,
  and ``preview_file`` + an explicit ``column_mapping`` let the user override the guess.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .header_detector import HeaderResult, detect_header_row
from .models import Transaction, Source, SourceType


# --------------------------------------------------------------------------
# Column auto-detection
# --------------------------------------------------------------------------

# Header-name patterns per field, in PRIORITY order: for each field the first pattern that matches a header wins
# (so 'Deal ID' is preferred to 'Payment ID' as the reference, and 'Booking Date' to 'Data Entry Date').
COLUMN_PATTERNS = {
    "date": ["transaction date", "txn date", "trans date", "booking date", "invoice date", "posting date",
             "payment date", "value date", "date"],
    "settlement_date": ["settlement date", "settled date", "settled on", "payout date", "settlement"],
    "amount": ["amount", "transaction amount", "net amount", "booking value", "debit", "credit", "value", "sum", "total"],
    "gross_amount": ["gross amount", "gross value", "amount paid", "gross"],
    "money_out": ["withdrawal amt", "withdrawl amt", "withdrawal amount", "withdrawal", "withdrawl", "withdraw",
                  "withdrawals", "wdl amt", "dr amount", "dr amt", "debits", "paid out", "money out", "dr"],
    "money_in": ["deposit amt", "deposit amount", "deposit", "deposits", "dep amt", "cr amount", "cr amt", "credits",
                 "paid in", "money in", "cr"],
    "reference": ["reference", "reference no", "reference number", "ref", "ref no", "invoice", "invoice no",
                  "invoice number", "deal id", "booking id", "order id", "txn id", "transaction id", "utr", "utr no",
                  "payment id", "doc no", "document", "check", "cheque", "chq", "instrument no", "voucher"],
    "vendor": ["vendor", "payee", "supplier", "customer name", "customer", "name", "counterparty", "merchant"],
    "account_code": ["account", "account code", "gl account", "acct", "account no"],
    "account_name": ["account name", "account description"],
    "description": ["description", "memo", "narrative", "narration", "particulars", "transaction details", "details", "remarks",
                    "notes"],
    "currency": ["currency", "ccy", "curr"],
}

# Fields a user can map by hand in the UI (label shown there).
FIELD_LABELS = {
    "date": "Date", "amount": "Amount", "money_out": "Money out (withdrawal / debit)", "money_in": "Money in (deposit / credit)",
    "reference": "Reference / ID", "vendor": "Name / vendor", "description": "Description", "settlement_date": "Settlement date",
    "gross_amount": "Gross amount (before fees)", "currency": "Currency", "account_code": "Account code", "account_name": "Account name",
}


_WHOLE_WORD_ONLY = {"dr", "cr"}   # too short to be a fragment: "dr" must not match "address", "cr" must not match "description"
_DATE_WORDS = {"date", "dt"}      # header words that mean "this is a date column" (e.g. HDFC "Value Dt")


def _norm(header: Any) -> str:
    return re.sub(r"[\s_\-:]+", " ", str(header).strip().lower()).strip()


def detect_columns(headers: list[str]) -> dict[str, str]:
    """Auto-detect a column mapping from headers.

    Two passes: first an *exact* header-name match for every field, then a *substring* match for the fields still
    unmapped. This stops a loose substring rule (e.g. 'name') from stealing a header that another field names
    exactly (e.g. 'Account Name'). Header names are compared case-insensitively with ``_``/``-``/``:`` as spaces.

    Returns a dict mapping field_name -> header_name.
    """
    cleaned = [(h, _norm(h)) for h in headers if h is not None]
    mapping: dict[str, str] = {}
    used: set[str] = set()

    for field_name, patterns in COLUMN_PATTERNS.items():
        for pattern in patterns:
            hit = next((h for h, n in cleaned if h not in used and n == pattern), None)
            if hit is not None:
                mapping[field_name] = hit
                used.add(hit)
                break

    for field_name, patterns in COLUMN_PATTERNS.items():
        if field_name in mapping:
            continue
        date_field = field_name in ("date", "settlement_date")
        for pattern in patterns:
            # a loose rule such as 'value' must not take a date column ('Value Date') as the amount
            hit = next((h for h, n in cleaned if h not in used
                        and (pattern in n.split() if pattern in _WHOLE_WORD_ONLY else pattern in n)
                        and (date_field or not _DATE_WORDS.intersection(n.split()))), None)
            if hit is not None:
                mapping[field_name] = hit
                used.add(hit)
                break

    # Bank statements: separate Withdrawal / Deposit columns ARE the amount. A loosely matched 'amount' (e.g. 'Closing
    # Balance'-style or 'Value ...' columns) must not override them.
    if mapping.get("money_out") and mapping.get("money_in") and "amount" in mapping             and _norm(mapping["amount"]) not in COLUMN_PATTERNS["amount"]:
        del mapping["amount"]

    return mapping


# --------------------------------------------------------------------------
# Value normalisation
# --------------------------------------------------------------------------

def _text(value: Any) -> str:
    """Cell value -> clean string ('' for None; 1001.0 -> '1001')."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def parse_amount(value: Any) -> tuple[float, bool]:
    """Parse an amount cell. Returns (amount, ok).

    Handles '$1,234.50', '(1,234.50)' and '1,234.50-' as negatives, currency
    symbols, and native numbers. Empty cells are (0.0, True); unparseable
    non-empty cells are (0.0, False) so the caller can warn.
    """
    if value is None:
        return 0.0, True
    if isinstance(value, bool):
        return 0.0, False
    if isinstance(value, (int, float)):
        return float(value), True
    s = str(value).strip()
    if not s or s in ("-", "--"):
        return 0.0, True
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    if s.endswith("-"):
        negative, s = True, s[:-1]
    s = re.sub(r"(?i)usd|eur|gbp|inr", "", s)
    s = re.sub(r"[^0-9.,\-+]", "", s)
    if "," in s and "." in s:
        # whichever separator comes last is the decimal point
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        # '12,50' -> decimal comma; '1,234' / '1,234,567' -> thousands separator
        s = s.replace(",", ".") if re.search(r",\d{1,2}$", s) and s.count(",") == 1 else s.replace(",", "")
    try:
        amount = float(s)
    except ValueError:
        return 0.0, False
    return (-abs(amount) if negative else amount), True


_NAMED_FORMATS = ["%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%d-%b-%y", "%d %B %Y", "%B %d, %Y", "%b %d %Y"]
_MDY_FORMATS = ["%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m-%d-%y", "%m.%d.%Y"]
_DMY_FORMATS = ["%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%d.%m.%Y"]
_NUMERIC_DATE = re.compile(r"^\s*(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b")


def infer_dayfirst(values: list[Any]) -> bool:
    """Decide whether ambiguous numeric dates in a column are D/M/Y (True) or M/D/Y (False).

    Looks for a value that can only be one or the other (25/12/2026 is day-first,
    12/25/2026 is month-first). If every value is ambiguous it defaults to M/D/Y.
    """
    for v in values:
        m = _NUMERIC_DATE.match(str(v)) if v is not None else None
        if not m:
            continue
        first, second = int(m.group(1)), int(m.group(2))
        if first > 12:
            return True
        if second > 12:
            return False
    return False


def normalize_date(value: Any, dayfirst: bool = False) -> str:
    """Convert a date cell to ISO 'YYYY-MM-DD'. Returns the stripped text unchanged if unparseable."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 20000 < value < 80000:  # Excel serial date
            return (datetime(1899, 12, 30) + timedelta(days=int(value))).strftime("%Y-%m-%d")
        return _text(value)
    s = str(value).strip()
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s).strftime("%Y-%m-%d")
    except ValueError:
        pass
    ordered = (_DMY_FORMATS + _MDY_FORMATS) if dayfirst else (_MDY_FORMATS + _DMY_FORMATS)
    for fmt in ["%Y/%m/%d", "%Y.%m.%d"] + ordered + _NAMED_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return s


def _is_iso_date(s: str) -> bool:
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


_TOTAL_ROW = re.compile(r"^\s*(grand\s+|sub\s*)?total\b", re.IGNORECASE)


# --------------------------------------------------------------------------
# Shared row -> Transaction conversion
# --------------------------------------------------------------------------

def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_source_id(path: Path) -> str:
    """Stable id from the file name AND content, so same-named different files don't collide
    and re-importing the identical file is idempotent."""
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", path.stem).strip("_") or "source"
    return f"src_{stem}_{_file_hash(path)[:8]}"


_CREDIT_WORDS = {"cr", "credit", "c", "deposit"}
_DEBIT_WORDS = {"dr", "debit", "d", "withdrawal"}


def _find_direction_column(headers: list[str], rows: list[dict], exclude: set[str]) -> str | None:
    """A column that only says Dr / Cr (or Debit / Credit) for each row, next to a single unsigned amount column."""
    for h in headers:
        if h in exclude:
            continue
        values = [_text(r.get(h)).lower() for r in rows if _text(r.get(h))]
        if len(values) >= 3 and len(values) >= 0.5 * len(rows) and \
                all(v in _CREDIT_WORDS or v in _DEBIT_WORDS for v in values):
            return h
    return None


def _find_debit_credit(headers: list[str]) -> tuple[str | None, str | None]:
    debit = next((h for h in headers if "debit" in str(h).lower()), None)
    credit = next((h for h in headers if "credit" in str(h).lower() and h != debit), None)
    return debit, credit


def _rows_to_transactions(path: Path, source_type: SourceType, headers: list[str],
                          rows: list[dict], column_mapping: dict[str, str] | None,
                          source_name: str | None = None) -> tuple[Source, list[Transaction]]:
    mapping = {k: v for k, v in (column_mapping or {}).items() if v} if column_mapping else detect_columns(headers)
    source_id = _make_source_id(path)
    warnings: list[str] = []

    def cell(row: dict, field_name: str) -> Any:
        header = mapping.get(field_name)
        return row.get(header) if header else None

    dayfirst = infer_dayfirst([cell(r, "date") for r in rows])
    settle_dayfirst = infer_dayfirst([cell(r, "settlement_date") for r in rows]) if "settlement_date" in mapping else dayfirst

    # Amount source: one amount column, OR separate money-out / money-in columns (bank statements), OR the
    # classic Debit/Credit pair (debit positive).
    out_col, in_col = mapping.get("money_out"), mapping.get("money_in")
    debit_col, credit_col = _find_debit_credit(headers)
    bank_like = source_type in (SourceType.BANK, SourceType.PROCESSOR)
    use_out_in = mapping.get("amount") is None and bool(out_col or in_col)
    use_debit_credit = (not use_out_in) and bool(
        debit_col and credit_col and mapping.get("amount") in (None, debit_col, credit_col))

    type_col = None
    if not use_out_in and not use_debit_credit and mapping.get("amount"):
        type_col = _find_direction_column(headers, rows, exclude=set(mapping.values()))

    transactions: list[Transaction] = []
    bad_amounts = bad_dates = skipped_totals = skipped_blank = 0

    for row in rows:
        date_text = normalize_date(cell(row, "date"), dayfirst)
        reference = _text(cell(row, "reference"))
        description = _text(cell(row, "description"))
        vendor = _text(cell(row, "vendor"))
        if "vendor" not in mapping:
            vendor = description  # no vendor column: the description is the best counterparty text we have

        labels = [t for t in (reference, vendor, description, _text(cell(row, "date"))) if t]
        if (not date_text or not _is_iso_date(date_text)) and any(_TOTAL_ROW.match(t) for t in labels):
            skipped_totals += 1
            continue

        if use_out_in:
            money_out, ok1 = parse_amount(row.get(out_col)) if out_col else (0.0, True)
            money_in, ok2 = parse_amount(row.get(in_col)) if in_col else (0.0, True)
            amount, ok = money_in - money_out, ok1 and ok2
        elif use_debit_credit:
            debit, ok1 = parse_amount(row.get(debit_col))
            credit, ok2 = parse_amount(row.get(credit_col))
            # Bank / processor statements describe money from the account's point of view: a credit is a deposit
            # (positive). Ledgers are the other way round: a debit to cash is a receipt (positive).
            amount = (credit - debit) if bank_like else (debit - credit)
            ok = ok1 and ok2
        else:
            amount, ok = parse_amount(cell(row, "amount"))
            if type_col:
                kind = _text(row.get(type_col)).lower()
                if kind in _CREDIT_WORDS or kind in _DEBIT_WORDS:
                    is_credit = kind in _CREDIT_WORDS
                    positive = is_credit if bank_like else not is_credit      # bank: credit = deposit; ledger: debit = receipt
                    amount = abs(amount) if positive else -abs(amount)

        if (not date_text or not _is_iso_date(date_text)) and ok and amount == 0:
            skipped_blank += 1          # header/footer/summary lines ("Opening Balance: ...") carry no date or amount
            continue
        if not ok:
            bad_amounts += 1
        if not date_text or not _is_iso_date(date_text):
            bad_dates += 1

        gross = None
        if "gross_amount" in mapping:
            g, g_ok = parse_amount(cell(row, "gross_amount"))
            gross = round(g, 4) if g_ok and g != 0 else None
        settle = normalize_date(cell(row, "settlement_date"), settle_dayfirst) if "settlement_date" in mapping else ""

        transactions.append(Transaction(
            id=f"txn_{source_id}_{len(transactions)}",
            source_id=source_id,
            date=date_text,
            amount=round(amount, 4),
            reference=reference,
            vendor=vendor,
            description=description,
            account_code=_text(cell(row, "account_code")),
            account_name=_text(cell(row, "account_name")),
            currency=_text(cell(row, "currency")) or "USD",
            raw_data={str(k): _text(v) for k, v in row.items() if k is not None},
            settlement_date=settle if _is_iso_date(settle) else "",
            gross_amount=gross,
        ))

    if "date" not in mapping:
        warnings.append("No date column detected; date-based matching will not work. Check the column mapping.")
    if "amount" not in mapping and not (use_out_in or use_debit_credit):
        warnings.append("No amount column detected; every amount was read as 0.")
    if bad_dates and "date" in mapping:
        warnings.append(f"{bad_dates} row(s) have a missing or unrecognised date (they can only match on exact reference).")
    if bad_amounts:
        warnings.append(f"{bad_amounts} row(s) had an unreadable amount and were set to 0.")
    if skipped_totals:
        warnings.append(f"{skipped_totals} 'Total' row(s) were skipped.")
    if skipped_blank:
        warnings.append(f"{skipped_blank} row(s) with no date and no amount (headers, footers, summaries) were skipped.")
    if type_col:
        warnings.append(f"Amount sign is taken from the '{type_col}' column "
                        + ("(Cr = deposit, Dr = withdrawal)." if bank_like else "(Dr = receipt, Cr = payment)."))
    if use_out_in:
        warnings.append("Amount = money in minus money out (deposits positive, withdrawals negative).")
    elif use_debit_credit:
        warnings.append("Amount = credit minus debit (deposits positive)." if bank_like
                        else "Amount = debit minus credit (receipts positive).")

    source = Source(
        id=source_id,
        name=source_name or path.stem,
        type=source_type,
        file_path=str(path),
        record_count=len(transactions),
        imported_at=datetime.now().isoformat(),
        column_mapping=mapping,
        warnings=warnings,
    )
    return source, transactions


def _drop_repeated_headers(headers: list[str], rows: list[dict]) -> list[dict]:
    """Remove rows that merely repeat the header (multi-page PDFs, stacked Excel tables)."""
    lowered = [str(h).strip().lower() for h in headers]
    kept = []
    for r in rows:
        vals = [str(r.get(h, "")).strip().lower() for h in headers]
        if vals == lowered:
            continue
        kept.append(r)
    return kept


# --------------------------------------------------------------------------
# Table readers: file -> (headers, rows)
# --------------------------------------------------------------------------

def _is_blank(row: list[Any]) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in row)


def _unique_headers(cells: list[Any]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for i, c in enumerate(cells, 1):
        name = str(c).strip() if c is not None and str(c).strip() else f"Col_{i}"
        n = seen.get(name, 0) + 1
        seen[name] = n
        out.append(name if n == 1 else f"{name} ({n})")
    return out


_SEPARATOR_CELL = re.compile(r"^[\s*=_~#\-]{3,}$")


def _is_separator_row(raw: list[Any]) -> bool:
    """A decorative line such as ``********  *****  ******`` (bank statements put one under the header)."""
    cells = [str(c) for c in raw if c is not None and str(c).strip()]
    return bool(cells) and all(_SEPARATOR_CELL.match(c) for c in cells)


# Where the transactions end and the statement's own totals / legal footer begin.
_END_OF_DATA = re.compile(r"^\W*(statement\s+summary|end\s+of\s+statement)", re.IGNORECASE)


def _ends_data(raw: list[Any]) -> bool:
    first = next((str(c) for c in raw if c is not None and str(c).strip()), "")
    return bool(_END_OF_DATA.match(first))


def _grid_to_table(grid: list[list[Any]], header: HeaderResult) -> tuple[list[str], list[dict]]:
    h_idx = header.row
    headers = _unique_headers(grid[h_idx])
    rows = []
    for raw in grid[h_idx + 1:]:
        if _ends_data(raw):
            break
        if _is_blank(raw) or _is_separator_row(raw):
            continue
        padded = list(raw) + [None] * (len(headers) - len(raw))
        rows.append(dict(zip(headers, padded)))
    return headers, _drop_repeated_headers(headers, rows)


def _csv_grid(path: Path) -> list[list[str]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = path.read_text(encoding="latin-1")
    lines = [ln for ln in text.splitlines()[:80] if ln.strip()]
    best, best_score = ",", 0
    for d in (",", ";", "\t", "|"):
        counts = [ln.count(d) for ln in lines if ln.count(d) > 0]
        if not counts:
            continue
        modal = max(set(counts), key=counts.count)
        score = modal * counts.count(modal)       # a consistent column count across many lines
        if score > best_score:
            best, best_score = d, score
    return [list(r) for r in csv.reader(io.StringIO(text, newline=""), delimiter=best)]


def _pdf_table(path: Path) -> tuple[list[str], list[dict]]:
    try:
        import pdfplumber
    except ImportError:
        raise ImportError("pdfplumber required. Install: pip install pdfplumber")

    all_rows: list[dict] = []
    all_headers: list[str] | None = None
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                if not table or len(table) < 2:
                    continue
                headers = [str(h).strip() if h else f"Col_{i}" for i, h in enumerate(table[0])]
                if all_headers is None:
                    all_headers = headers
                for row in table[1:]:
                    if all(v is None or str(v).strip() == "" for v in row):
                        continue
                    all_rows.append({h: (row[i] if i < len(row) else None) for i, h in enumerate(headers)})
    if not all_rows:
        raise ValueError("No tables found in PDF. Scanned/image-only PDFs are not supported (OCR is not implemented).")
    return all_headers or [], _drop_repeated_headers(all_headers or [], all_rows)


def _excel_grid(path: Path, sheet_name: str | None = None) -> tuple[list[list[Any]], str]:
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        return [list(r) for r in ws.iter_rows(values_only=True)], ws.title
    finally:
        wb.close()


def _xls_grid(path: Path, sheet_name: str | None = None) -> tuple[list[list[Any]], str]:
    """Read a legacy binary Excel (.xls) sheet. Real date cells become ``datetime``; blank cells become ``None``."""
    try:
        import xlrd
    except ImportError:  # pragma: no cover
        raise ImportError("xlrd is required to read .xls files. Install: pip install xlrd") from None

    book = xlrd.open_workbook(str(path), on_demand=True)
    try:
        sheet = book.sheet_by_name(sheet_name) if sheet_name else book.sheet_by_index(0)
        grid: list[list[Any]] = []
        for r in range(sheet.nrows):
            row: list[Any] = []
            for cell in sheet.row(r):
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    row.append(None)
                elif cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
                    except Exception:
                        row.append(cell.value)
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    row.append(bool(cell.value))
                elif cell.ctype == xlrd.XL_CELL_ERROR:
                    row.append(None)
                else:
                    row.append(cell.value)
            grid.append(row)
        return grid, sheet.name
    finally:
        book.release_resources()


# --------------------------------------------------------------------------
# Voucher-style ledgers (Tally "Ledger Vouchers" exports)
# --------------------------------------------------------------------------
# One entry spans several lines:   dated line  ->  Date | Cr/Dr | ledger name | ... | Vch type | Vch no | Debit | Credit
#                                  narration   ->  (no date) the bank text, tab separated
#                                  split lines ->  (no date) the other ledgers of a multi-line voucher, with amounts
# The dated line already carries the net amount, so the narration is folded into it and the split lines are dropped.

_DIRECTION = {"cr", "dr"}
_LEADING_DATE = re.compile(r"^\s*\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\s*")


def _collapse_voucher_rows(headers: list[str], rows: list[dict]) -> list[dict]:
    if len(headers) < 4 or len(rows) < 20:
        return rows
    date_h = detect_columns(headers).get("date")
    if date_h is None:
        return rows
    dir_h = next((h for h in headers if h != date_h
                  and sum(1 for r in rows if _text(r.get(h)).lower() in _DIRECTION) >= 0.2 * len(rows)
                  and all(_text(r.get(h)).lower() in _DIRECTION for r in rows if _text(r.get(h)) and _text(r.get(date_h)))), None)
    if dir_h is None:
        return rows
    i = headers.index(dir_h)
    if i + 1 >= len(headers):
        return rows
    name_h = headers[i + 1]
    amount_hs = [h for h in headers if _norm(h) in ("debit", "credit", "debit amount", "credit amount", "amount")]

    out: list[dict] = []
    current: dict | None = None
    for r in rows:
        if _text(r.get(date_h)):                       # a dated line starts a new entry
            current = dict(r)
            current[dir_h] = _text(r.get(name_h))      # the ledger name is the useful text, not "Cr"/"Dr"
            out.append(current)
            continue
        text = _text(r.get(name_h)) or _text(r.get(dir_h))
        has_amount = any(_text(r.get(h)) for h in amount_hs)
        if current is not None and text and not has_amount:   # narration line: the bank's own wording and reference numbers
            narration = _LEADING_DATE.sub("", text.replace("\t", " ")).strip()
            current[dir_h] = f"{current[dir_h]} | {narration}".strip(" |")
        # a line with an amount is another ledger of a split voucher: the dated line already carries the net amount
    return out



def read_table_ex(path: Path, sheet_name: str | None = None) -> tuple[list[str], list[dict], HeaderResult]:
    """Read any supported file into ``(headers, rows, header_result)``. The header row is found by the ensemble
    detector in :mod:`yoraito_recon.header_detector`, so account-detail blocks above the table are skipped."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        headers, rows = _pdf_table(path)
        return headers, rows, HeaderResult(0, "high")
    if suffix == ".csv":
        grid = _csv_grid(path)
        kwargs = {"csv_path": str(path)}
    elif suffix == ".xlsx":
        grid, title = _excel_grid(path, sheet_name)
        kwargs = {"xlsx_path": str(path), "sheet_name": title}
    elif suffix == ".xls":
        grid, _title = _xls_grid(path, sheet_name)
        kwargs = {}
    else:
        raise ValueError(f"Unsupported file format: {suffix}")
    if not grid or all(_is_blank(r) for r in grid):
        raise ValueError("The file is empty.")
    header = detect_header_row(grid, detect_columns, **kwargs)
    headers, rows = _grid_to_table(grid, header)
    rows = _collapse_voucher_rows(headers, rows)
    return headers, rows, header


def read_table(path: Path, sheet_name: str | None = None) -> tuple[list[str], list[dict], int]:
    """Like :func:`read_table_ex` but returns just the 0-based header row index."""
    headers, rows, header = read_table_ex(path, sheet_name)
    return headers, rows, header.row


# --------------------------------------------------------------------------
# Public parse functions
# --------------------------------------------------------------------------

def parse_file(path: Path, source_type: SourceType = SourceType.GL,
               column_mapping: dict[str, str] | None = None,
               sheet_name: str | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a file (CSV, .xlsx, .xls or text PDF) into a Source and its Transactions."""
    path = Path(path)
    headers, rows, _ = read_table_ex(path, sheet_name)
    return _rows_to_transactions(path, source_type, headers, rows, column_mapping)


def parse_files(paths: list[Path], source_type: SourceType = SourceType.GL,
                column_mapping: dict[str, str] | None = None,
                source_name: str | None = None) -> tuple[Source, list[Transaction]]:
    """Parse several files with the same layout (e.g. one bank statement per month) into ONE source."""
    paths = [Path(p) for p in paths]
    if len(paths) == 1:
        source, txs = parse_file(paths[0], source_type, column_mapping)
        if source_name:
            source.name = source_name
        return source, txs
    parts = [(p, *parse_file(p, source_type, column_mapping)) for p in paths]
    digest = hashlib.sha1("|".join(sorted(src.id for _, src, _ in parts)).encode()).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", source_name or "combined").strip("_") or "combined"
    source_id = f"src_{stem}_{digest}"
    transactions: list[Transaction] = []
    for path, _src, txs in parts:
        for t in txs:
            t.source_id = source_id
            t.id = f"txn_{source_id}_{len(transactions)}"
            t.raw_data = {**t.raw_data, "source_file": path.name}
            transactions.append(t)
    first = parts[0][1]
    warnings = []
    for _, src, _ in parts:
        for w in src.warnings:
            if w not in warnings:
                warnings.append(w)
    source = Source(id=source_id, name=source_name or f"{len(paths)} files", type=source_type,
                    file_path=str(paths[0]), record_count=len(transactions), imported_at=datetime.now().isoformat(),
                    column_mapping=first.column_mapping, warnings=warnings)
    return source, transactions


def parse_csv(path: Path, source_type: SourceType = SourceType.GL,
              column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a CSV file into a Source and list of Transactions."""
    return parse_file(Path(path), source_type, column_mapping)


def parse_excel(path: Path, source_type: SourceType = SourceType.GL,
                column_mapping: dict[str, str] | None = None,
                sheet_name: str | None = None) -> tuple[Source, list[Transaction]]:
    """Parse an Excel file into a Source and list of Transactions."""
    return parse_file(Path(path), source_type, column_mapping, sheet_name)


def parse_pdf(path: Path, source_type: SourceType = SourceType.GL,
              column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a text-based PDF containing tables. (Scanned PDFs need OCR, which is not implemented.)"""
    return parse_file(Path(path), source_type, column_mapping)


def suggest_source_type(headers: list[str], mapping: dict[str, str]) -> tuple[str | None, str]:
    """Guess from the CONTENT (not the file name) whether a table is a ledger or a bank statement.

    A Tally / accounting-package export has voucher columns ('Vch Type', 'Vch No.'); a bank statement has separate
    withdrawal / deposit columns. Returns ``(type, why)`` or ``(None, '')`` when it can't tell."""
    names = [_norm(h) for h in headers if h is not None]
    if any(n.startswith("vch ") or n in ("voucher type", "voucher no", "voucher number") for n in names):
        return "gl", "it has voucher columns (Vch Type / Vch No.), like an accounting-package ledger such as Tally"
    if mapping.get("money_out") and mapping.get("money_in"):
        return "bank", "it has separate Withdrawal and Deposit columns, like a bank statement"
    return None, ""


def preview_file(path: Path, source_type: SourceType = SourceType.GL,
                 column_mapping: dict[str, str] | None = None, sample: int = 5) -> dict:
    """Show how a file would be read, without saving anything.

    Returns the headers, the auto-detected mapping, the mapping actually used, a few raw rows, a few parsed
    transactions, statistics (row count, date range, totals) and the parser's warnings.
    """
    path = Path(path)
    headers, rows, header = read_table_ex(path)
    detected = detect_columns(headers)
    source, txns = _rows_to_transactions(path, source_type, headers, rows, column_mapping)
    dates = sorted(t.date for t in txns if _is_iso_date(t.date))
    return {
        "headers": headers,
        "header_row": header.row + 1,
        "header_confidence": header.confidence,
        "header_engines": header.votes,
        "detected": detected,
        "mapping": source.column_mapping,
        "fields": FIELD_LABELS,
        "raw_sample": [{h: _text(r.get(h))[:40] for h in headers} for r in rows[:sample]],
        "parsed_sample": [{"date": t.date, "amount": t.amount, "reference": t.reference, "vendor": t.vendor,
                           "settlement_date": t.settlement_date, "gross_amount": t.gross_amount} for t in txns[:sample]],
        "stats": {"rows": len(txns), "date_min": dates[0] if dates else None, "date_max": dates[-1] if dates else None,
                  "amount_total": round(sum(t.amount for t in txns), 2),
                  "credits": sum(1 for t in txns if t.amount > 0), "debits": sum(1 for t in txns if t.amount < 0),
                  "zero_amounts": sum(1 for t in txns if t.amount == 0)},
        "warnings": source.warnings,
        "suggested_type": suggest_source_type(headers, detected)[0],
        "suggested_reason": suggest_source_type(headers, detected)[1],
    }
