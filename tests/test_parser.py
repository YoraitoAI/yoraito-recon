"""Tests for yoraito-recon parser."""

from datetime import datetime
from pathlib import Path

import pytest

from yoraito_recon.models import SourceType
from yoraito_recon.parser import (
    detect_columns, infer_dayfirst, normalize_date, parse_amount, parse_csv, parse_excel, parse_file,
)


def test_detect_columns_basic():
    headers = ["Date", "Amount", "Reference", "Vendor", "Description"]
    mapping = detect_columns(headers)
    assert mapping["date"] == "Date"
    assert mapping["amount"] == "Amount"
    assert mapping["reference"] == "Reference"
    assert mapping["vendor"] == "Vendor"
    assert mapping["description"] == "Description"


def test_detect_columns_debit_credit():
    headers = ["Date", "Debit", "Credit", "Description"]
    mapping = detect_columns(headers)
    assert mapping["date"] == "Date"
    assert mapping.get("amount") == "Debit"  # debit column detected as amount


def test_detect_columns_exact_header_beats_loose_match():
    """Regression: 'description' used to be claimed as the vendor before a real 'vendor' column."""
    mapping = detect_columns(["Description", "Amount", "Reference", "Vendor", "Date"])
    assert mapping["vendor"] == "Vendor"
    assert mapping["description"] == "Description"


def test_detect_columns_account_name_not_stolen_by_vendor():
    mapping = detect_columns(["Date", "Amount", "Account Name", "Payee"])
    assert mapping["account_name"] == "Account Name"
    assert mapping["vendor"] == "Payee"


def test_parse_csv_basic(tmp_path):
    csv_content = "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n2026-01-16,500.00,INV-002,Beta"
    path = tmp_path / "test.csv"
    path.write_text(csv_content)
    source, txns = parse_csv(path, SourceType.GL)
    assert source.name == "test"
    assert source.type == SourceType.GL
    assert len(txns) == 2
    assert txns[0].amount == 1000.0
    assert txns[0].reference == "INV-001"
    assert txns[0].vendor == "Acme"
    assert source.record_count == 2
    assert source.column_mapping["vendor"] == "Vendor"


def test_parse_csv_debit_credit(tmp_path):
    csv_content = "Date,Debit,Credit,Description\n2026-01-15,1000.00,0.00,Payment\n2026-01-16,0.00,500.00,Receipt"
    path = tmp_path / "test.csv"
    path.write_text(csv_content)
    source, txns = parse_csv(path, SourceType.BANK)
    assert len(txns) == 2
    assert txns[0].amount == -1000.0  # a bank 'debit' is money out; deposits are positive
    assert txns[1].amount == 500.0
    _, gl = parse_csv(path, SourceType.GL)          # a ledger debit to cash is a receipt
    assert [t.amount for t in gl] == [1000.0, -500.0]


def test_vendor_falls_back_to_description(tmp_path):
    path = tmp_path / "bank.csv"
    path.write_text("Date,Narrative,Amount\n2026-01-15,Globex wire,10.00\n")
    _, txns = parse_csv(path)
    assert txns[0].vendor == "Globex wire"


def test_source_id_depends_on_content_not_just_name(tmp_path):
    a, b = tmp_path / "x" / "data.csv", tmp_path / "y" / "data.csv"
    a.parent.mkdir(); b.parent.mkdir()
    a.write_text("Date,Amount\n2026-01-01,1\n")
    b.write_text("Date,Amount\n2026-01-01,2\n")
    sa, _ = parse_csv(a)
    sb, _ = parse_csv(b)
    sa2, _ = parse_csv(a)
    assert sa.id != sb.id          # same file name, different content -> no collision
    assert sa.id == sa2.id         # same content -> stable (re-import is idempotent)


def test_parse_csv_semicolon_and_quoted_newline(tmp_path):
    path = tmp_path / "semi.csv"
    path.write_text('Date;Amount;Vendor\n2026-01-15;10,50;"Acme\nCorp"\n')
    _, txns = parse_csv(path)
    assert txns[0].amount == 10.5
    assert "Acme" in txns[0].vendor


def test_parse_csv_skips_total_rows_and_reports_warnings(tmp_path):
    path = tmp_path / "t.csv"
    path.write_text("Date,Amount,Vendor\n2026-01-15,10.00,Acme\n,10.00,Total\n2026-01-16,abc,Beta\n")
    source, txns = parse_csv(path)
    assert len(txns) == 2
    assert any("Total" in w for w in source.warnings)
    assert any("unreadable amount" in w for w in source.warnings)


def test_parse_file_unsupported(tmp_path):
    path = tmp_path / "test.txt"
    path.write_text("hello")
    with pytest.raises(ValueError):
        parse_file(path)


def test_parse_file_xls_rejected(tmp_path):
    path = tmp_path / "test.xls"
    path.write_bytes(b"fake")
    with pytest.raises(ValueError, match="not supported"):
        parse_file(path)


def test_parse_pdf_no_tables(tmp_path):
    """PDF with no tables should raise ValueError."""
    pytest.importorskip("reportlab")
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    from yoraito_recon.parser import parse_pdf

    path = tmp_path / "test.pdf"
    SimpleDocTemplate(str(path), pagesize=letter).build([Paragraph("Hello World", getSampleStyleSheet()["Normal"])])
    with pytest.raises(ValueError, match="No tables"):
        parse_pdf(path)


# -- amounts ---------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("1000", 1000.0), ("$1,234.50", 1234.5), ("(1,234.50)", -1234.5), ("1,234.50-", -1234.5),
    ("-5.25", -5.25), ("1.234,56", 1234.56), ("12,50", 12.5), ("1,234", 1234.0), ("USD 99.00", 99.0),
    ("", 0.0), (None, 0.0), (42, 42.0), (3.5, 3.5),
])
def test_parse_amount(raw, expected):
    amount, ok = parse_amount(raw)
    assert ok and amount == pytest.approx(expected)


def test_parse_amount_unreadable():
    assert parse_amount("n/a") == (0.0, False)


# -- dates -----------------------------------------------------------------

@pytest.mark.parametrize("raw,dayfirst,expected", [
    ("2026-01-15", False, "2026-01-15"),
    ("2026-01-15 10:30:00", False, "2026-01-15"),
    ("2026-01-15T10:30:00", False, "2026-01-15"),
    ("2026/01/15", False, "2026-01-15"),
    ("01/15/2026", False, "2026-01-15"),
    ("15/01/2026", True, "2026-01-15"),
    ("03/04/2026", False, "2026-03-04"),
    ("03/04/2026", True, "2026-04-03"),
    ("15-Jan-2026", False, "2026-01-15"),
    ("Jan 15, 2026", False, "2026-01-15"),
    ("", False, ""),
    ("not a date", False, "not a date"),
])
def test_normalize_date(raw, dayfirst, expected):
    assert normalize_date(raw, dayfirst) == expected


def test_normalize_date_native_types():
    assert normalize_date(datetime(2026, 1, 15, 9, 0)) == "2026-01-15"
    assert normalize_date(46037) == "2026-01-15"  # Excel serial


def test_infer_dayfirst():
    assert infer_dayfirst(["25/12/2026", "01/02/2026"]) is True
    assert infer_dayfirst(["12/25/2026", "01/02/2026"]) is False
    assert infer_dayfirst(["01/02/2026"]) is False  # all ambiguous -> US M/D/Y


def test_us_style_bank_dates_become_iso_so_they_can_match(tmp_path):
    """Regression: non-ISO dates used to make every date comparison fail (9999 days apart)."""
    path = tmp_path / "bank.csv"
    path.write_text("Date,Amount\n10/01/2026,5.00\n")
    _, txns = parse_csv(path)
    assert txns[0].date == "2026-10-01"


# -- excel -----------------------------------------------------------------

def test_multi_table_detection(tmp_path):
    """A second table (with a repeated header) on the same sheet is not turned into a junk row."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"], ws["B1"] = "Date", "Amount"
    ws["A2"], ws["B2"] = "2026-01-15", 1000
    ws["A4"], ws["B4"] = "Date", "Amount"
    ws["A5"], ws["B5"] = "2026-01-16", 500
    path = tmp_path / "multi.xlsx"
    wb.save(path)
    source, txns = parse_excel(path)
    assert [t.amount for t in txns] == [1000.0, 500.0]


def test_excel_title_rows_above_header_are_skipped(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "ACME Corp - Bank statement"
    ws["A3"], ws["B3"], ws["C3"] = "Posting Date", "Amount", "Reference"
    ws["A4"], ws["B4"], ws["C4"] = datetime(2026, 1, 15), 1000.5, 12345
    path = tmp_path / "bank.xlsx"
    wb.save(path)
    _, txns = parse_excel(path)
    assert len(txns) == 1
    assert txns[0].date == "2026-01-15"
    assert txns[0].amount == 1000.5
    assert txns[0].reference == "12345"  # numeric reference is not rendered as '12345.0'
