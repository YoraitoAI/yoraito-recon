"""Data ingestion and column auto-detection for yoraito-recon.

CSV, Excel (.xlsx) and text-based PDF tables are all reduced to the same
row-dict shape and then converted to ``Transaction`` objects by one shared
function, so every format gets identical date/amount handling.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import Transaction, Source, SourceType


# --------------------------------------------------------------------------
# Column auto-detection
# --------------------------------------------------------------------------

# Header-name patterns per field. Order matters only as a tie-break.
COLUMN_PATTERNS = {
    "date": ["date", "transaction date", "posting date", "value date", "txn date", "trans date"],
    "amount": ["amount", "debit", "credit", "value", "sum", "total", "net amount", "transaction amount"],
    "reference": ["reference", "ref", "invoice", "invoice no", "invoice number", "doc no", "document",
                  "check", "cheque", "voucher"],
    "vendor": ["vendor", "payee", "supplier", "customer", "name", "counterparty", "merchant"],
    "account_code": ["account", "account code", "gl account", "acct", "account no"],
    "account_name": ["account name", "account description"],
    "description": ["description", "memo", "narrative", "details", "notes"],
    "currency": ["currency", "ccy", "curr"],
}


def detect_columns(headers: list[str]) -> dict[str, str]:
    """Auto-detect a column mapping from headers.

    Two passes: first an *exact* header-name match for every field, then a
    *substring* match for the fields still unmapped. This stops a loose
    substring rule (e.g. 'name') from stealing a header that another field
    names exactly (e.g. 'Account Name').

    Returns a dict mapping field_name -> header_name.
    """
    cleaned = [(h, str(h).strip().lower()) for h in headers if h is not None]
    mapping: dict[str, str] = {}
    used: set[str] = set()

    for field_name, patterns in COLUMN_PATTERNS.items():
        for header, lower in cleaned:
            if header not in used and lower in patterns:
                mapping[field_name] = header
                used.add(header)
                break

    for field_name, patterns in COLUMN_PATTERNS.items():
        if field_name in mapping:
            continue
        for header, lower in cleaned:
            if header not in used and any(p in lower for p in patterns):
                mapping[field_name] = header
                used.add(header)
                break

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


def _find_debit_credit(headers: list[str]) -> tuple[str | None, str | None]:
    debit = next((h for h in headers if "debit" in str(h).lower()), None)
    credit = next((h for h in headers if "credit" in str(h).lower() and h != debit), None)
    return debit, credit


def _rows_to_transactions(path: Path, source_type: SourceType, headers: list[str],
                          rows: list[dict], column_mapping: dict[str, str] | None,
                          source_name: str | None = None) -> tuple[Source, list[Transaction]]:
    mapping = dict(column_mapping) if column_mapping else detect_columns(headers)
    source_id = _make_source_id(path)
    warnings: list[str] = []

    def cell(row: dict, field_name: str) -> Any:
        header = mapping.get(field_name)
        return row.get(header) if header else None

    dayfirst = infer_dayfirst([cell(r, "date") for r in rows])
    debit_col, credit_col = _find_debit_credit(headers)
    use_debit_credit = bool(debit_col and credit_col and mapping.get("amount") in (None, debit_col, credit_col))

    transactions: list[Transaction] = []
    bad_amounts = bad_dates = skipped_totals = 0

    for row in rows:
        date_text = normalize_date(cell(row, "date"), dayfirst)
        reference = _text(cell(row, "reference"))
        description = _text(cell(row, "description"))
        vendor = _text(cell(row, "vendor"))
        if "vendor" not in mapping:
            vendor = description  # no vendor column: the description is the best counterparty text we have

        if not date_text and any(_TOTAL_ROW.match(t) for t in (reference, vendor, description) if t):
            skipped_totals += 1
            continue

        if use_debit_credit:
            debit, ok1 = parse_amount(row.get(debit_col))
            credit, ok2 = parse_amount(row.get(credit_col))
            amount, ok = debit - credit, ok1 and ok2
        else:
            amount, ok = parse_amount(cell(row, "amount"))
        if not ok:
            bad_amounts += 1
        if date_text and not _is_iso_date(date_text):
            bad_dates += 1
        elif not date_text:
            bad_dates += 1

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
        ))

    if "date" not in mapping:
        warnings.append("No date column detected; date-based matching will not work. Check the column mapping.")
    if "amount" not in mapping and not use_debit_credit:
        warnings.append("No amount column detected; every amount was read as 0.")
    if bad_dates and "date" in mapping:
        warnings.append(f"{bad_dates} row(s) have a missing or unrecognised date (they can only match on exact reference).")
    if bad_amounts:
        warnings.append(f"{bad_amounts} row(s) had an unreadable amount and were set to 0.")
    if skipped_totals:
        warnings.append(f"{skipped_totals} 'Total' row(s) were skipped.")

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
# Format readers
# --------------------------------------------------------------------------

def parse_csv(path: Path, source_type: SourceType = SourceType.GL,
              column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a CSV file into a Source and list of Transactions."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = path.read_text(encoding="latin-1")
    first_line = text.lstrip("\r\n").split("\n", 1)[0]
    counts = {d: first_line.count(d) for d in (",", ";", "\t", "|")}
    delimiter = max(counts, key=counts.get) if max(counts.values()) > 0 else ","
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    rows = [r for r in reader if any((v or "").strip() for k, v in r.items() if k is not None and isinstance(v, str))]
    rows = _drop_repeated_headers(headers, rows)
    return _rows_to_transactions(path, source_type, headers, rows, column_mapping)


def _find_header_row(grid: list[list[Any]]) -> int:
    """Index of the header row: the first row (within the first 20) that looks like column
    names, so title/preamble rows above the table are skipped. Defaults to the first non-empty row."""
    first_non_empty = next((i for i, r in enumerate(grid) if any(c is not None and str(c).strip() for c in r)), 0)
    for i, row in enumerate(grid[:20]):
        labels = [str(c).strip() for c in row if c is not None and str(c).strip()]
        if len(labels) >= 2 and len(detect_columns(labels)) >= 2:
            return i
    return first_non_empty


def parse_excel(path: Path, source_type: SourceType = SourceType.GL,
                column_mapping: dict[str, str] | None = None,
                sheet_name: str | None = None) -> tuple[Source, list[Transaction]]:
    """Parse an Excel file into a Source and list of Transactions."""
    import openpyxl

    path = Path(path)
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.active
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()

    if not grid:
        raise ValueError("The Excel sheet is empty.")
    h_idx = _find_header_row(grid)
    headers = [str(c).strip() if c is not None and str(c).strip() else f"Col_{i}"
               for i, c in enumerate(grid[h_idx], 1)]
    rows = []
    for raw in grid[h_idx + 1:]:
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in raw):
            continue
        rows.append(dict(zip(headers, raw)))
    rows = _drop_repeated_headers(headers, rows)
    return _rows_to_transactions(path, source_type, headers, rows, column_mapping)


def parse_pdf(path: Path, source_type: SourceType = SourceType.GL,
              column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a text-based PDF containing tables. (Scanned PDFs need OCR, which is not implemented.)"""
    path = Path(path)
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

    return _rows_to_transactions(path, source_type, all_headers or [], _drop_repeated_headers(all_headers or [], all_rows),
                                 column_mapping)


def parse_file(path: Path, source_type: SourceType = SourceType.GL,
               column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a file based on its extension."""
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix == ".csv":
        return parse_csv(path, source_type, column_mapping)
    elif suffix == ".pdf":
        return parse_pdf(path, source_type, column_mapping)
    elif suffix in (".xlsx", ".xls"):
        if suffix == ".xls":
            raise ValueError("Legacy .xls files not supported. Save as .xlsx first.")
        return parse_excel(path, source_type, column_mapping)
    else:
        raise ValueError(f"Unsupported file format: {suffix}")
