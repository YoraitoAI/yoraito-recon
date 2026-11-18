"""Messy real-world exports: header detection, bank statements, processor reports, column preview/override."""

import csv
import io
from pathlib import Path

import pytest
from openpyxl import Workbook

from yoraito_recon.header_detector import detect_header_row, multi_signal_scorer
from yoraito_recon.models import SourceType
from yoraito_recon.parser import detect_columns, parse_file, preview_file

SCENARIO = Path(__file__).resolve().parent.parent / "samples" / "scenarios" / "8-razorpay-three-way"


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    return path


BANK_HEADER = ["Transaction Date", "Transaction Details", "Cheque ID", "Value Date", "Withdrawl Amt", "Deposit Amt", "Balance (INR)"]


def bank_rows(preamble_lines=30):
    pre = [["ACCOUNT DETAILS", "", "", "", "", "", ""]] + [["Account Name:", "DEMO LTD", "Home Branch:", "BR(1)", "", "", ""]] * 3
    pre += [["", f"ADDRESS LINE {i}", "", "", "", "", ""] for i in range(preamble_lines - 4)]
    return pre + [BANK_HEADER,
                  ["13/04/2026", "NEFT-ACME SETTLEMENT", "", "13/04/2026", "", "1,500.00", "11,500.00"],
                  ["14/04/2026", "UPI-HOTEL", "", "14/04/2026", "400.50", "", "11,099.50"],
                  ["Opening Balance:", "INR 10,000.00", "Count Of Debit:", "1", "", "", ""]]


# -- header detection ----------------------------------------------------------

def test_header_scorer_prefers_a_header_row_to_data_and_preamble():
    header = multi_signal_scorer(tuple(BANK_HEADER), 7)
    data = multi_signal_scorer(("13/04/2026", "NEFT-ACME", "", "13/04/2026", "", "1,500.00", "11,500.00"), 7)
    preamble = multi_signal_scorer(("Account Name:", "DEMO LTD", "Home Branch:", "BR(1)"), 4)
    title = multi_signal_scorer(("Customer statement generated on 13 April 2026 for the period", "", ""), 3)
    assert header > preamble > data
    assert header > title


@pytest.mark.parametrize("preamble", [0, 1, 7, 30, 90])
def test_header_is_found_below_any_amount_of_preamble(tmp_path, preamble):
    path = write_csv(tmp_path / "bank.csv", bank_rows(preamble_lines=max(preamble, 4)) if preamble else [BANK_HEADER] + bank_rows(4)[-3:])
    result = preview_file(path, SourceType.BANK)
    assert result["stats"]["rows"] == 2 and result["header_confidence"] == "high"
    assert result["mapping"]["date"] == "Transaction Date"


def test_all_engines_agree_on_a_csv_and_on_an_excel_version(tmp_path):
    rows = bank_rows(12)
    csv_path = write_csv(tmp_path / "b.csv", rows)
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    xlsx_path = tmp_path / "b.xlsx"
    wb.save(xlsx_path)
    expected = 12
    for path in (csv_path, xlsx_path):
        p = preview_file(path, SourceType.BANK)
        assert p["header_row"] == expected + 1 and p["header_confidence"] == "high"
        assert len(set(p["header_engines"].values())) == 1 and len(p["header_engines"]) >= 3


def test_header_detection_function_reports_low_confidence_when_unsure():
    grid = [["a", "b", "c"], ["1", "2", "3"], ["4", "5", "6"]]
    result = detect_header_row(grid, detect_columns)
    assert result.row == 0                                   # falls back to the first row
    assert detect_header_row([], detect_columns).confidence == "low"


def test_excel_with_title_and_merged_banner_rows(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Monthly Sales Report", None, None, None])
    ws.merge_cells("A1:D1")
    ws.append(["Generated 17-Nov-2026", None, None, None])
    ws.append([None, None, None, None])
    ws.append(["Booking Date", "Deal ID", "Customer Name", "Booking Value"])
    ws.append(["01-Apr-26", 1001, "Asha", 5000])
    path = tmp_path / "sales.xlsx"
    wb.save(path)
    p = preview_file(path, SourceType.GL)
    assert p["header_row"] == 4 and p["stats"]["rows"] == 1
    assert p["mapping"] == {"date": "Booking Date", "amount": "Booking Value", "reference": "Deal ID", "vendor": "Customer Name"}


# -- bank statements -----------------------------------------------------------

def test_bank_statement_with_withdrawal_and_deposit_columns(tmp_path):
    path = write_csv(tmp_path / "bank.csv", bank_rows(30))
    source, txns = parse_file(path, SourceType.BANK)
    assert source.column_mapping["money_in"] == "Deposit Amt" and source.column_mapping["money_out"] == "Withdrawl Amt"
    assert "amount" not in source.column_mapping and "Balance (INR)" not in source.column_mapping.values()
    assert [(t.date, t.amount) for t in txns] == [("2026-04-13", 1500.0), ("2026-04-14", -400.5)]   # dd/mm/yyyy, signed
    assert any("were skipped" in w for w in source.warnings)                                         # the footer line


def test_value_date_is_not_mistaken_for_the_amount(tmp_path):
    p = preview_file(write_csv(tmp_path / "b.csv", bank_rows(6)), SourceType.BANK)
    assert p["mapping"].get("amount") is None
    assert detect_columns(["Value Date", "Narration", "Amount"]) == {"date": "Value Date", "amount": "Amount", "description": "Narration"}


@pytest.mark.parametrize("kind,expected", [(SourceType.BANK, [-1000.0, 500.0]), (SourceType.PROCESSOR, [-1000.0, 500.0]),
                                           (SourceType.GL, [1000.0, -500.0]), (SourceType.SUBLEDGER, [1000.0, -500.0])])
def test_debit_credit_sign_depends_on_whose_point_of_view(tmp_path, kind, expected):
    path = tmp_path / "x.csv"
    path.write_text("Date,Debit,Credit,Description\n2026-01-15,1000.00,0.00,A\n2026-01-16,0.00,500.00,B\n")
    assert [t.amount for t in parse_file(path, kind)[1]] == expected


def test_footer_rows_with_text_in_the_date_column_are_skipped_but_real_rows_with_bad_dates_are_kept(tmp_path):
    path = tmp_path / "x.csv"
    path.write_text("Date,Amount,Description\n2026-01-15,100,A\nsometime,50,B\nOpening Balance:,0,\nClosing:,,\n")
    source, txns = parse_file(path, SourceType.GL)
    assert [t.amount for t in txns] == [100.0, 50.0]
    assert any("unrecognised date" in w for w in source.warnings)


# -- bookings / processor files ----------------------------------------------------

def test_booking_date_beats_entry_date_and_deal_id_beats_payment_id():
    bookings = ["data_entry_date", "deal_id", "ops_converted_version_id", "deal_name", "booking_date", "booking_value", "trip_start_date"]
    assert detect_columns(bookings) == {"date": "booking_date", "amount": "booking_value", "reference": "deal_id", "vendor": "deal_name"}
    razorpay = ["Payment ID", "Booking ID", "Deal ID", "Customer Name", "Value Date", "Settlement Date", "Net Amount", "Fee", "Tax",
                "Gross Amount"]
    m = detect_columns(razorpay)
    assert m["reference"] == "Deal ID" and m["settlement_date"] == "Settlement Date" and m["date"] == "Value Date"
    assert m["amount"] == "Net Amount" and m["gross_amount"] == "Gross Amount"


def test_processor_file_keeps_net_gross_and_settlement_date():
    source, txns = parse_file(SCENARIO / "razorpay.csv", SourceType.PROCESSOR)
    t = txns[0]
    assert t.gross_amount and t.amount == pytest.approx(t.gross_amount * 0.98, abs=0.01)
    assert t.settlement_date.startswith("2026-06") and t.reference.startswith("4020")


def test_the_scenario_files_are_read_as_documented():
    bank = preview_file(SCENARIO / "bank.csv", SourceType.BANK)
    assert bank["header_row"] == 12 and bank["stats"]["rows"] == 9 and bank["stats"]["credits"] == 6 and bank["stats"]["debits"] == 3
    books = preview_file(SCENARIO / "bookings.csv", SourceType.GL)
    assert books["mapping"]["date"] == "booking_date" and books["mapping"]["reference"] == "deal_id"


# -- preview & manual mapping ------------------------------------------------------

def test_preview_shape_and_manual_override(tmp_path):
    path = SCENARIO / "razorpay.csv"
    auto = preview_file(path, SourceType.PROCESSOR)
    assert {"headers", "header_row", "header_confidence", "detected", "mapping", "fields", "raw_sample", "parsed_sample", "stats",
            "warnings"} <= set(auto)
    assert auto["mapping"]["reference"] == "Deal ID" and len(auto["parsed_sample"]) == 5
    mapping = dict(auto["mapping"], reference="Payment ID", amount="Gross Amount", settlement_date="")
    manual = preview_file(path, SourceType.PROCESSOR, mapping)
    assert manual["mapping"]["reference"] == "Payment ID" and "settlement_date" not in manual["mapping"]
    assert manual["parsed_sample"][0]["reference"].startswith("pay_") and manual["parsed_sample"][0]["settlement_date"] == ""


def test_duplicate_and_blank_headers_are_made_unique(tmp_path):
    path = write_csv(tmp_path / "d.csv", [["Date", "Amount", "Amount", "", "Reference"], ["2026-01-01", "5", "6", "x", "R1"]])
    p = preview_file(path, SourceType.GL)
    assert p["headers"] == ["Date", "Amount", "Amount (2)", "Col_4", "Reference"]


def test_empty_and_unreadable_files_raise_clear_errors(tmp_path):
    empty = tmp_path / "e.csv"
    empty.write_text("")
    with pytest.raises(ValueError, match="empty"):
        parse_file(empty, SourceType.GL)
    with pytest.raises(ValueError, match="Unsupported"):
        parse_file(tmp_path / "x.txt", SourceType.GL)
