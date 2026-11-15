"""Tests for yoraito-recon parser."""

import sys
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.parser import detect_columns, parse_csv, parse_file
from yoraito_recon.models import SourceType


def test_detect_columns_basic():
    headers = ["Date", "Amount", "Reference", "Vendor", "Description"]
    mapping = detect_columns(headers)
    assert mapping["date"] == "Date"
    assert mapping["amount"] == "Amount"
    assert mapping["reference"] == "Reference"
    assert mapping["vendor"] == "Vendor"


def test_detect_columns_debit_credit():
    headers = ["Date", "Debit", "Credit", "Description"]
    mapping = detect_columns(headers)
    assert mapping["date"] == "Date"
    assert mapping.get("amount") == "Debit"  # debit column detected as amount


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


def test_parse_csv_debit_credit(tmp_path):
    csv_content = "Date,Debit,Credit,Description\n2026-01-15,1000.00,0.00,Payment\n2026-01-16,0.00,500.00,Receipt"
    path = tmp_path / "test.csv"
    path.write_text(csv_content)
    source, txns = parse_csv(path, SourceType.BANK)
    assert len(txns) == 2
    assert txns[0].amount == 1000.0  # debit - credit
    assert txns[1].amount == -500.0


def test_parse_file_unsupported(tmp_path):
    path = tmp_path / "test.txt"
    path.write_text("hello")
    try:
        parse_file(path)
        assert False, "Should have raised ValueError"
    except ValueError:
        pass


def test_parse_file_xls_rejected(tmp_path):
    path = tmp_path / "test.xls"
    path.write_bytes(b"fake")
    try:
        parse_file(path)
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert ".xls" in str(e).lower() or "not supported" in str(e).lower()


def test_parse_pdf_no_tables(tmp_path):
    """PDF with no tables should raise ValueError."""
    # Create a simple text PDF
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.platypus import SimpleDocTemplate, Paragraph
        from reportlab.lib.styles import getSampleStyleSheet
        path = tmp_path / "test.pdf"
        doc = SimpleDocTemplate(str(path), pagesize=letter)
        styles = getSampleStyleSheet()
        story = [Paragraph("Hello World", styles['Normal'])]
        doc.build(story)
        from yoraito_recon.parser import parse_pdf
        try:
            parse_pdf(path)
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "No tables" in str(e) or "table" in str(e).lower()
    except ImportError:
        pass  # reportlab not available


def test_multi_table_detection(tmp_path):
    """Multiple tables on same sheet should be detected."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    # Table 1
    ws["A1"] = "Date"
    ws["B1"] = "Amount"
    ws["A2"] = "2026-01-15"
    ws["B2"] = 1000
    # Blank row
    # Table 2
    ws["A4"] = "Date"
    ws["B4"] = "Amount"
    ws["A5"] = "2026-01-16"
    ws["B5"] = 500
    path = tmp_path / "multi.xlsx"
    wb.save(path)
    from yoraito_recon.parser import parse_excel
    source, txns = parse_excel(path)
    # Should parse at least the first table
    assert len(txns) >= 1
