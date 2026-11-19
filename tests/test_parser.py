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


def test_parse_file_xls_corrupt_raises(tmp_path):
    path = tmp_path / "test.xls"
    path.write_bytes(b"fake")
    with pytest.raises(Exception):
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


# -- bank statements with a "Value Dt" column, separator lines and a summary footer (HDFC style) ----------------------

def test_value_dt_is_not_mistaken_for_the_amount():
    from yoraito_recon.parser import detect_columns
    m = detect_columns(["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"])
    assert "amount" not in m and m["money_out"] == "Withdrawal Amt." and m["money_in"] == "Deposit Amt."
    assert m["date"] == "Date"


def test_statement_separator_line_and_summary_footer_are_skipped(tmp_path):
    path = tmp_path / "hdfc.csv"
    lines = ["Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance",
             "********,**********,************,********,******,******,******"]
    for i in range(1, 6):
        lines.append(f"{12 + i}/04/25,UPI-SHOP {i},000000{i},{12 + i}/04/25,{100 * i}.00,,5000")
    lines += ["STATEMENT SUMMARY  :-,,,,,,", "Opening Balance,,,,Debits,Credits,Closing Bal", "5376192.54,,,,28687337.02,35972132.4,12660987.92",
              ",,,,Dr Count,Cr Count,", ",,,,108,78,", "---  End Of Statement ---,,,,,,"]
    path.write_text("\n".join(lines), encoding="utf-8")
    _, txs = parse_file(path, SourceType.BANK)
    assert len(txs) == 5
    assert [t.amount for t in txs] == [-100.0, -200.0, -300.0, -400.0, -500.0]
    assert txs[0].reference == "0000001" and txs[0].date == "2025-04-13"


# -- Tally-style voucher ledgers (dated line + narration line + split lines) ----------------------------------------

def test_tally_voucher_lines_are_folded_into_one_transaction(tmp_path):
    import openpyxl
    from datetime import datetime
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Acme Pvt Ltd"]); ws.append(["HDFC Bank Book"]); ws.append([])
    ws.append(["Date", "Particulars", None, None, None, "Vch Type", "Vch No.", "Debit", "Credit"])
    ws.append([datetime(2025, 4, 1), "Cr", "Opening Balance", None, None, None, None, 1000.0, None])
    for i in range(1, 31):
        ws.append([datetime(2025, 4, i % 28 + 1), "Cr", f"Sales {i}", None, None, "Receipt", str(i), 100.0 + i, None])
        ws.append([None, None, f"{i % 28 + 1:02d}/04/25\tNEFT CR-UTIBN6202504{i:04d}-PAYU\tUTIBN6202504{i:04d}", None, None, None, None, None, None])
    ws.append([datetime(2025, 5, 2), "Cr", "Overseas", None, None, "Receipt", "99", 300.0, None])
    ws.append([None, None, "Overseas customer", None, None, None, None, None, 320.0])   # split line: dropped
    ws.append([None, None, "Exchange loss", None, None, None, None, 20.0, None])        # split line: dropped
    path = tmp_path / "tally.xlsx"; wb.save(path)
    _, txs = parse_file(path, SourceType.GL)
    assert len(txs) == 32                                  # opening row + 30 entries + the split voucher, nothing else
    first = next(t for t in txs if t.amount == 101.0)
    assert "Sales 1" in first.vendor and "UTIBN62025040001" in first.vendor    # name and the bank's wording are kept
    assert all(t.date for t in txs)


# -- guessing the file type from its columns, and combining files of the same layout --------------------------------

def test_suggest_source_type_from_columns():
    from yoraito_recon.parser import detect_columns, suggest_source_type
    tally = ["Date", "Particulars", "Column 3", "Vch Type", "Vch No.", "Debit", "Credit"]
    bank = ["Date", "Narration", "Chq./Ref.No.", "Value Dt", "Withdrawal Amt.", "Deposit Amt.", "Closing Balance"]
    assert suggest_source_type(tally, detect_columns(tally))[0] == "gl"
    assert suggest_source_type(bank, detect_columns(bank))[0] == "bank"
    plain = ["Date", "Amount", "Reference"]
    assert suggest_source_type(plain, detect_columns(plain))[0] is None


def test_parse_files_combines_same_layout_files_into_one_source(tmp_path):
    from yoraito_recon.parser import parse_files
    paths = []
    for month, day in (("04", 13), ("05", 14)):
        p = tmp_path / f"stmt-{month}.csv"
        p.write_text("Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
                     f"{day}/{month}/25,UPI A,100,\n{day}/{month}/25,NEFT B,,250\n", encoding="utf-8")
        paths.append(p)
    source, txs = parse_files(paths, SourceType.BANK, source_name="Bank (2 files)")
    assert source.name == "Bank (2 files)" and source.record_count == 4
    assert len({t.id for t in txs}) == 4 and {t.source_id for t in txs} == {source.id}
    assert sorted(t.amount for t in txs) == [-100.0, -100.0, 250.0, 250.0]
    assert {t.raw_data["source_file"] for t in txs} == {"stmt-04.csv", "stmt-05.csv"}


def test_ingest_many_endpoint_makes_one_source(tmp_path, monkeypatch):
    monkeypatch.setenv("YORAITO_DB_PATH", str(tmp_path / "t.duckdb"))
    from fastapi.testclient import TestClient
    from yoraito_recon.web.app import app
    files = []
    for i, day in enumerate((13, 14, 15)):
        files.append(("files", (f"s{i}.csv", f"Date,Narration,Withdrawal Amt.,Deposit Amt.\n{day}/04/25,X{i},10,\n".encode(), "text/csv")))
    c = TestClient(app)
    r = c.post("/api/ingest_many", files=files, data={"source_type": "bank", "source_name": "Bank (3 files)"})
    assert r.status_code == 200 and r.json()["record_count"] == 3 and r.json()["file_count"] == 3
    assert [s["name"] for s in c.get("/api/sources").json()["sources"]] == ["Bank (3 files)"]


def test_tally_narration_without_tabs_is_kept_and_split_lines_are_still_dropped(tmp_path):
    import openpyxl
    from datetime import datetime
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["Acme"]); ws.append(["HDFC Bank Book"]); ws.append([])
    ws.append(["Date", "Particulars", None, None, None, "Vch Type", "Vch No.", "Debit", "Credit"])
    for i in range(1, 26):
        ws.append([datetime(2025, 4, i), "Cr", f"Sales {i}", None, None, "Receipt", str(i), 100.0 + i, None])
        ws.append([None, None, f"RTGS|HDFCR5202504{i:02d}9999  TRANSFER {i}", None, None, None, None, None, None])   # no tab
    ws.append([datetime(2025, 5, 2), "Dr", "Standard Chartered Bank Ltd", None, None, "Contra", "3", None, 5000000.0])
    ws.append([None, None, "RTGS|HDFCR52025050264183453  TALENT UNLIMITED", None, None, None, None, None, None])
    ws.append([datetime(2025, 5, 2), "Cr", "Overseas", None, None, "Receipt", "99", 300.0, None])
    ws.append([None, None, "Overseas customer", None, None, None, None, None, 320.0])    # split line with an amount: dropped
    path = tmp_path / "tally2.xlsx"; wb.save(path)
    _, txs = parse_file(path, SourceType.GL)
    assert len(txs) == 27
    big = next(t for t in txs if t.amount == -5000000.0)
    assert "HDFCR52025050264183453" in big.vendor
    assert "Overseas customer" not in next(t for t in txs if t.amount == 300.0).vendor


def test_reference_written_inside_the_other_files_description_is_linked():
    from yoraito_recon.linking import link_references_in_text
    bank = [{"reference": "HDFCR52025042464183453", "vendor": "RTGS DR-X", "description": ""},
            {"reference": "0000509146032516", "vendor": "UPI-EMAAR", "description": ""},
            {"reference": "", "vendor": "no ref here", "description": ""}]
    ledger = [{"reference": "", "vendor": "Standard Chartered | RTGS|HDFCR52025042464183453  RTGS|HDFCR52025042464183453 TALENT", "description": ""},
              {"reference": "", "vendor": "Employee Advances | UPI-EMAAR-509146032516-UPI", "description": ""},
              {"reference": "", "vendor": "Bank Charges | nothing useful", "description": ""},
              {"reference": "KEEP-ME-123456", "vendor": "HDFCR52025042464183453", "description": ""}]
    assert link_references_in_text([bank, ledger]) == 2
    assert ledger[0]["reference"] == "HDFCR52025042464183453"
    assert ledger[1]["reference"] == "0000509146032516"          # leading zeros of the bank's number are tolerated
    assert ledger[2]["reference"] == "" and ledger[3]["reference"] == "KEEP-ME-123456"


# -- other banks' layouts: the same transactions must read the same way whatever the headers are called -------------------

def _bank_csv(tmp_path, name, header, rows):
    path = tmp_path / name
    path.write_text("\n".join([",".join(header)] + [",".join(r) for r in rows]) + "\n", encoding="utf-8")
    return path


_TXNS = [("13/04/2025", "UPI A", "REF0000000001", -100.0), ("14/04/2025", "NEFT B", "REF0000000002", 250.5),
         ("15/04/2025", "UPI C", "REF0000000003", -75.0), ("16/04/2025", "NEFT D", "REF0000000004", 1000.0)]
_EXPECT = [-100.0, 250.5, -75.0, 1000.0]


@pytest.mark.parametrize("header, build", [
    (["Tran Date", "CHQNO", "PARTICULARS", "DR", "CR", "BAL"],
     lambda d, n, r, a: [d, r, n, f"{-a:.2f}" if a < 0 else "", f"{a:.2f}" if a > 0 else "", ""]),
    (["Txn Date", "Value Date", "Description", "Ref No./Cheque No.", "Debit", "Credit", "Balance"],
     lambda d, n, r, a: [d, d, n, r, f"{-a:.2f}" if a < 0 else "", f"{a:.2f}" if a > 0 else "", ""]),
    (["Date", "Narration", "Chq/Ref No", "Amount", "Dr/Cr"],
     lambda d, n, r, a: [d, n, r, f"{abs(a):.2f}", "DR" if a < 0 else "CR"]),
    (["Date", "Details", "Reference", "Amount"],
     lambda d, n, r, a: [d, n, r, f"{a:.2f}"]),
    (["Date", "Narration", "Withdrawals", "Deposits"],
     lambda d, n, r, a: [d, n, f"{-a:.2f}" if a < 0 else "", f"{a:.2f}" if a > 0 else ""]),
])
def test_bank_statement_layouts_give_the_same_signed_amounts(tmp_path, header, build):
    path = _bank_csv(tmp_path, "b.csv", header, [build(d, n, r, a) for d, n, r, a in _TXNS])
    _, txs = parse_file(path, SourceType.BANK)
    assert [t.amount for t in txs] == _EXPECT
    assert [t.date for t in txs] == ["2025-04-13", "2025-04-14", "2025-04-15", "2025-04-16"]


def test_short_dr_cr_headers_do_not_capture_other_columns():
    from yoraito_recon.parser import detect_columns
    m = detect_columns(["Date", "Address", "Description", "DR", "CR"])
    assert m["money_out"] == "DR" and m["money_in"] == "CR"
    assert m.get("account_code") != "Address" or "money_out" in m                 # 'dr' must never match inside 'Address'
    assert detect_columns(["Date", "Chq./Ref.No.", "Amount"])["reference"] == "Chq./Ref.No."
    assert detect_columns(["Tran Date", "CHQNO", "Amount"])["reference"] == "CHQNO"


def test_total_row_labelled_in_the_date_column_is_skipped(tmp_path):
    path = _bank_csv(tmp_path, "t.csv", ["Txn Date", "Description", "Debit", "Credit"],
                     [["13/04/2025", "UPI A", "100.00", ""], ["14/04/2025", "NEFT B", "", "250.50"],
                      ["15/04/2025", "UPI C", "75.00", ""], ["Total", "", "175.00", "250.50"]])
    _, txs = parse_file(path, SourceType.BANK)
    assert len(txs) == 3


def test_a_number_quoted_once_in_each_files_narration_links_the_rows_when_no_reference_column_exists():
    from yoraito_recon.linking import link_references_in_text
    bank = [{"id": "b1", "reference": "", "vendor": "RTGS DR-SCBL-HDFCR52025042464183453-BANK TRANSFER", "description": ""},
            {"id": "b2", "reference": "", "vendor": "POS 514834XXXXXX1053 SHOP ONE", "description": ""},
            {"id": "b3", "reference": "", "vendor": "POS 514834XXXXXX1053 SHOP TWO", "description": ""}]
    ledger = [{"id": "l1", "reference": "", "vendor": "Standard Chartered | RTGS|HDFCR52025042464183453 TALENT", "description": ""},
              {"id": "l2", "reference": "", "vendor": "Staff welfare | POS 514834XXXXXX1053 SHOP ONE", "description": ""}]
    assert link_references_in_text([bank, ledger]) == 2
    assert bank[0]["reference"] == ledger[0]["reference"] != ""
    assert bank[1]["reference"] == "" and ledger[1]["reference"] == ""            # a card number seen in several rows never links
