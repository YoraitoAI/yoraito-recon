"""Data ingestion and column auto-detection for yoraito-recon."""

from __future__ import annotations

import csv
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import Transaction, Source, SourceType


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


# Column name patterns for auto-detection
COLUMN_PATTERNS = {
    "date": ["date", "transaction date", "posting date", "value date", "txn date", "trans date"],
    "amount": ["amount", "debit", "credit", "value", "sum", "total", "net amount", "transaction amount"],
    "reference": ["reference", "ref", "invoice", "invoice no", "invoice number", "doc no", "document", "check", "cheque", "voucher"],
    "vendor": ["vendor", "payee", "supplier", "customer", "name", "counterparty", "merchant", "description"],
    "account_code": ["account", "account code", "gl account", "acct", "account no"],
    "account_name": ["account name", "account description"],
    "description": ["description", "memo", "narrative", "details", "notes"],
    "currency": ["currency", "ccy", "curr"],
}


def detect_columns(headers: list[str]) -> dict[str, str]:
    """Auto-detect column mapping from headers.

    Returns dict mapping field_name -> header_name.
    """
    mapping = {}
    used = set()

    for field, patterns in COLUMN_PATTERNS.items():
        for header in headers:
            if header in used:
                continue
            header_lower = header.strip().lower()
            for pattern in patterns:
                if pattern == header_lower or pattern in header_lower:
                    mapping[field] = header
                    used.add(header)
                    break
            if field in mapping:
                break

    return mapping


def parse_csv(path: Path, source_type: SourceType = SourceType.GL,
              column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a CSV file into a Source and list of Transactions."""
    path = Path(path)
    with open(path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        rows = list(reader)

    if not column_mapping:
        column_mapping = detect_columns(headers)

    source = Source(
        id=f"src_{path.stem}",
        name=path.stem,
        type=source_type,
        file_path=str(path),
        record_count=len(rows),
        imported_at=datetime.now().isoformat(),
    )

    transactions = []
    for i, row in enumerate(rows):
        date_val = row.get(column_mapping.get("date", ""), "")
        amount_val = row.get(column_mapping.get("amount", ""), "0")
        ref_val = row.get(column_mapping.get("reference", ""), "")
        vendor_val = row.get(column_mapping.get("vendor", ""), "")
        acct_code = row.get(column_mapping.get("account_code", ""), "")
        acct_name = row.get(column_mapping.get("account_name", ""), "")
        desc = row.get(column_mapping.get("description", ""), "")
        currency = row.get(column_mapping.get("currency", ""), "USD")

        # Parse amount (handle debit/credit columns)
        try:
            amount = float(str(amount_val).replace(",", "").replace("$", "").strip())
        except (ValueError, TypeError):
            amount = 0.0

        # Handle separate debit/credit columns
        debit_col = None
        credit_col = None
        for h in headers:
            hl = h.strip().lower()
            if "debit" in hl:
                debit_col = h
            if "credit" in hl:
                credit_col = h
        if debit_col and credit_col:
            try:
                debit = float(str(row.get(debit_col, "0")).replace(",", "").replace("$", "").strip() or "0")
                credit = float(str(row.get(credit_col, "0")).replace(",", "").replace("$", "").strip() or "0")
                amount = debit - credit
            except (ValueError, TypeError):
                pass

        txn = Transaction(
            id=f"txn_{source.id}_{i}",
            source_id=source.id,
            date=str(date_val).strip(),
            amount=round(amount, 4),
            reference=str(ref_val).strip(),
            vendor=str(vendor_val).strip(),
            description=str(desc).strip(),
            account_code=str(acct_code).strip(),
            account_name=str(acct_name).strip(),
            currency=str(currency).strip() or "USD",
            raw_data=dict(row),
        )
        transactions.append(txn)

    return source, transactions


def parse_excel(path: Path, source_type: SourceType = SourceType.GL,
               column_mapping: dict[str, str] | None = None,
               sheet_name: str | None = None) -> tuple[Source, list[Transaction]]:
    """Parse an Excel file into a Source and list of Transactions."""
    import openpyxl

    path = Path(path)
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet_name] if sheet_name else wb.active

    headers = [str(cell.value).strip() if cell.value is not None else f"Col_{i}"
               for i, cell in enumerate(ws[1], 1)]

    rows = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if all(v is None for v in row):
            continue
        rows.append(dict(zip(headers, row)))

    if not column_mapping:
        column_mapping = detect_columns(headers)

    source = Source(
        id=f"src_{path.stem}",
        name=path.stem,
        type=source_type,
        file_path=str(path),
        record_count=len(rows),
        imported_at=datetime.now().isoformat(),
    )

    transactions = []
    for i, row in enumerate(rows):
        date_val = row.get(column_mapping.get("date", ""), "")
        amount_val = row.get(column_mapping.get("amount", ""), 0)
        ref_val = row.get(column_mapping.get("reference", ""), "")
        vendor_val = row.get(column_mapping.get("vendor", ""), "")
        acct_code = row.get(column_mapping.get("account_code", ""), "")
        acct_name = row.get(column_mapping.get("account_name", ""), "")
        desc = row.get(column_mapping.get("description", ""), "")
        currency = row.get(column_mapping.get("currency", ""), "USD")

        # Format date
        if isinstance(date_val, datetime):
            date_val = date_val.strftime("%Y-%m-%d")
        elif isinstance(date_val, (int, float)):
            # Excel serial date
            from datetime import timedelta
            date_val = (datetime(1899, 12, 30) + timedelta(days=int(date_val))).strftime("%Y-%m-%d")

        try:
            amount = float(str(amount_val).replace(",", "").replace("$", "").strip() or "0")
        except (ValueError, TypeError):
            amount = 0.0

        txn = Transaction(
            id=f"txn_{source.id}_{i}",
            source_id=source.id,
            date=str(date_val).strip() if date_val else "",
            amount=round(amount, 4),
            reference=str(ref_val).strip() if ref_val else "",
            vendor=str(vendor_val).strip() if vendor_val else "",
            description=str(desc).strip() if desc else "",
            account_code=str(acct_code).strip() if acct_code else "",
            account_name=str(acct_name).strip() if acct_name else "",
            currency=str(currency).strip() if currency else "USD",
            raw_data={k: (str(v) if v is not None else "") for k, v in row.items()},
        )
        transactions.append(txn)

    return source, transactions




def parse_pdf(path: Path, source_type: SourceType = SourceType.GL,
              column_mapping: dict[str, str] | None = None) -> tuple[Source, list[Transaction]]:
    """Parse a PDF file into a Source and list of Transactions."""
    path = Path(path)
    try:
        import pdfplumber
    except ImportError:
        raise ImportError("pdfplumber required. Install: pip install pdfplumber")

    all_rows = []
    all_headers = None

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables()
            for table in tables:
                if not table or len(table) < 2:
                    continue
                headers = [str(h).strip() if h else f"Col_{i}" for i, h in enumerate(table[0])]
                if all_headers is None:
                    all_headers = headers
                for row in table[1:]:
                    if all(v is None or str(v).strip() == "" for v in row):
                        continue
                    row_dict = {}
                    for i, h in enumerate(headers):
                        val = row[i] if i < len(row) else None
                        row_dict[h] = val
                    all_rows.append(row_dict)

    if not all_rows:
        raise ValueError("No tables found in PDF. If scanned, install pytesseract and pdf2image.")

    if not column_mapping:
        column_mapping = detect_columns(all_headers or [])

    from datetime import datetime as dt
    source = Source(
        id=f"src_{path.stem}",
        name=path.stem,
        type=source_type,
        file_path=str(path),
        record_count=len(all_rows),
        imported_at=dt.now().isoformat(),
    )

    transactions = []
    for i, row in enumerate(all_rows):
        date_val = row.get(column_mapping.get("date", ""), "")
        amount_val = row.get(column_mapping.get("amount", ""), 0)
        ref_val = row.get(column_mapping.get("reference", ""), "")
        vendor_val = row.get(column_mapping.get("vendor", ""), "")
        acct_code = row.get(column_mapping.get("account_code", ""), "")
        acct_name = row.get(column_mapping.get("account_name", ""), "")
        desc = row.get(column_mapping.get("description", ""), "")
        currency = row.get(column_mapping.get("currency", ""), "USD")

        if isinstance(date_val, (int, float)):
            from datetime import timedelta
            date_val = (dt(1899, 12, 30) + timedelta(days=int(date_val))).strftime("%Y-%m-%d")

        try:
            amount = float(str(amount_val).replace(",", "").replace("$", "").strip() or "0")
        except (ValueError, TypeError):
            amount = 0.0

        txn = Transaction(
            id=f"txn_{source.id}_{i}",
            source_id=source.id,
            date=str(date_val).strip() if date_val else "",
            amount=round(amount, 4),
            reference=str(ref_val).strip() if ref_val else "",
            vendor=str(vendor_val).strip() if vendor_val else "",
            description=str(desc).strip() if desc else "",
            account_code=str(acct_code).strip() if acct_code else "",
            account_name=str(acct_name).strip() if acct_name else "",
            currency=str(currency).strip() if currency else "USD",
            raw_data={k: (str(v) if v is not None else "") for k, v in row.items()},
        )
        transactions.append(txn)

    return source, transactions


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
