"""The behaviours behind the redesigned workbook: out-of-scope money, split settlements, 'close' totals, what totals
explain, and the Full matches / Partial matches / To review sheets."""

import csv
import io
import shutil
from pathlib import Path

import pytest
from openpyxl import load_workbook

from yoraito_recon import workflow
from yoraito_recon.storage import ReconStore

SCENARIO = Path(__file__).resolve().parent.parent / "samples" / "scenarios" / "8-razorpay-three-way"
FILES = [("bookings.csv", "gl", "Bookings"), ("razorpay.csv", "processor", "Razorpay"), ("bank.csv", "bank", "Bank")]


def run(tmp_path, edit=None, **kw):
    work = tmp_path / "w"
    shutil.copytree(SCENARIO, work)
    if edit:
        edit(work)
    with ReconStore(str(tmp_path / "t.duckdb")) as store:
        for name, kind, label in FILES:
            workflow.ingest_file(store, work / name, kind, label)
        results = workflow.run_reconciliation(store, **kw)
        _, data = workflow.build_excel(store)
    return results, load_workbook(io.BytesIO(data))


def edit_bank(work, fn):
    path = work / "bank.csv"
    rows = list(csv.reader(open(path, encoding="utf-8")))
    csv.writer(open(path, "w", newline="", encoding="utf-8")).writerows(fn(rows))


def link(results, kind):
    return next(l for l in results["totals"] if l["kind"] == kind)


# -- out of scope ---------------------------------------------------------------

def test_money_out_with_no_counterpart_direction_is_out_of_scope_not_an_exception(tmp_path):
    results, wb = run(tmp_path)
    s = results["summary"]
    assert s["out_of_scope"] == 3 and s["total_transactions"] == 30                       # 33 rows - 3 withdrawals
    assert any("3 'Bank' row(s) of money out" in n for n in s["notes"])
    assert all(t["amount"] > 0 for rows in results["unmatched"].values() for t in rows)
    bank = list(wb["Bank"].iter_rows(values_only=True))
    assert sum(1 for r in bank[1:] if r[5] == "Out of scope") == 3
    assert all(r[0] != "Transaction" or "NEFT-HOTEL" not in str(r) for r in wb["To review"].iter_rows(values_only=True))


def test_negative_amounts_are_not_out_of_scope_when_other_files_have_them_too(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text("Date,Reference,Amount\n2026-01-05,INV-1,100\n2026-01-06,INV-2,-40\n")
    b.write_text("Date,Reference,Amount\n2026-01-05,INV-1,100\n2026-01-06,INV-2,-40\n")
    with ReconStore(str(tmp_path / "x.duckdb")) as store:
        workflow.ingest_file(store, a, "gl", "A")
        workflow.ingest_file(store, b, "bank", "B")
        r = workflow.run_reconciliation(store)
    assert r["summary"]["out_of_scope"] == 0 and r["summary"]["match_rate"] == 100.0


# -- totals: split settlements and 'close' ---------------------------------------------

def test_one_batch_paid_as_two_credits_is_matched(tmp_path):
    def split(rows):
        out = []
        for r in rows:
            if len(r) > 5 and r[5] == "137,200.00":
                out += [r[:5] + ["100,000.00"] + r[6:], [r[0], "NEFT-RAZORPAY SETTLEMENT 1506 PART 2", "", r[3], "", "37,200.00", r[6]]]
            else:
                out.append(r)
        return out
    results, _ = run(tmp_path, lambda w: edit_bank(w, split))
    row = {r["key"]: r for r in link(results, "settlement")["rows"]}["2026-06-15"]
    assert row["status"] == "balanced" and row["b_count"] == 2 and row["b_total"] == 137200.0
    assert "paid out as 2 credits" in row["label"]


def test_small_differences_are_close_and_the_tolerance_is_adjustable(tmp_path):
    def shave(rows):
        return [[*r[:5], "151,898.00", *r[6:]] if len(r) > 5 and r[5] == "151,900.00" else r for r in rows]
    strict, _ = run(tmp_path / "s", lambda w: edit_bank(w, shave), totals_tolerance_pct=0)
    loose, _ = run(tmp_path / "l", lambda w: edit_bank(w, shave), totals_tolerance_pct=0.1)
    key = "2026-06-16"
    assert {r["key"]: r for r in link(strict, "settlement")["rows"]}[key]["status"] == "a_higher"
    close = {r["key"]: r for r in link(loose, "settlement")["rows"]}[key]
    assert close["status"] == "close" and close["difference"] == 2.0
    assert link(loose, "settlement")["summary"]["close"] == 1
    assert loose["summary"]["totals_attention"] == strict["summary"]["totals_attention"] - 1


def test_fee_sized_gap_on_a_deal_is_close_with_a_percentage_tolerance(tmp_path):
    results, _ = run(tmp_path / "p", totals_tolerance_pct=10)               # deal ...004: booked 60,000, paid 65,000 (+8.3%)
    row = {r["key"]: r for r in link(results, "reference")["rows"]}["402000000004"]
    assert row["status"] == "close"
    assert [l["kind"] for l in results["totals"]] == ["reference", "settlement", "residual"]   # a loose tolerance invents no links


# -- what totals explain leaves the exception list --------------------------------------

def test_transactions_covered_by_totals_are_not_exceptions(tmp_path):
    results, wb = run(tmp_path)
    assert results["summary"]["open_exceptions"] == 0 and results["exceptions"] == []
    assert results["summary"]["covered_by_totals"] > 15
    razorpay = list(wb["Razorpay"].iter_rows(values_only=True))[1:]
    statuses = {r[5] for r in razorpay}
    assert "Matched - partial" in statuses and "No counterpart" not in statuses     # every payment is in a deal and a batch
    assert results["summary"]["no_counterpart"] == 0 and results["summary"]["reconciled_rate"] == 100.0


# -- the workbook ------------------------------------------------------------------------

def test_workbook_sheets_and_the_to_review_list(tmp_path):
    results, wb = run(tmp_path)
    assert wb.sheetnames == ["Summary", "To review", "Differences", "Full matches", "Partial matches", "Totals - by ID", "Totals - batches",
                             "Totals - direct pay", "Bookings", "Razorpay", "Bank"]
    summary = {r[0]: r[1] for r in wb["Summary"].iter_rows(values_only=True) if r[0]}
    # every item has a counterpart; what is left are differences: an overpaid deal, a payment for an unknown deal, a short settlement
    assert summary["Status"].startswith("RECONCILED WITH DIFFERENCES")
    assert "Totals tolerance (%)" in summary and summary["Transactions compared"].startswith("30 (plus 3 out of scope)")
    assert any("balanced" in str(v) for k, v in summary.items() if "by reference" in str(k))
    assert any(str(k).endswith("running balance") or "duplicate rows" in str(k) for k in summary)          # input checks
    assert len(list(wb["To review"].iter_rows(values_only=True))) == 1                                     # header only
    diffs = list(wb["Differences"].iter_rows(values_only=True))[1:]
    meanings = sorted(r[8] for r in diffs)
    assert len(diffs) == 3 and any(m.startswith("Paid 3,700.00 more") for m in meanings)
    assert any(m.startswith("The bank credit is 500.00 short") for m in meanings) and any("not in Bookings" in m for m in meanings)


def test_summary_control_totals_split_money_in_and_out(tmp_path):
    _, wb = run(tmp_path)
    rows = list(wb["Summary"].iter_rows(values_only=True))
    head = next(i for i, r in enumerate(rows) if r[0] == "File" and r[4] == "Money in #")
    bank = next(r for r in rows[head + 1:] if r[0] == "Bank")
    assert bank[4] == 6 and bank[6] == 3 and bank[5] > 0 > bank[7] and bank[11] == 3     # 6 credits, 3 withdrawals, 3 out of scope


def test_partial_and_full_matches_are_on_separate_sheets(tmp_path):
    a, b = tmp_path / "gl.csv", tmp_path / "bank.csv"
    a.write_text("Date,Reference,Vendor,Amount\n2026-01-05,INV-1,Acme,500\n2026-01-06,INV-2,Globex,3000\n2026-01-07,INV-3,Stark,900\n")
    b.write_text("Date,Reference,Vendor,Amount\n2026-01-05,INV-1,Acme,500\n2026-01-06,,Globex ach,1000\n2026-01-06,,Globex wire,2000\n"
                 "2026-01-07,,Lockbox,400\n2026-01-07,,Other,500\n")
    with ReconStore(str(tmp_path / "x.duckdb")) as store:
        workflow.ingest_file(store, a, "gl", "GL")
        workflow.ingest_file(store, b, "bank", "Bank")
        workflow.run_reconciliation(store)
        _, data = workflow.build_excel(store)
    wb = load_workbook(io.BytesIO(data))
    full = list(wb["Full matches"].iter_rows(values_only=True))
    partial = list(wb["Partial matches"].iter_rows(values_only=True))
    assert {r[1] for r in full[1:]} == {"Exact"} and {r[0] for r in full[1:]} == {"F001"}
    assert partial[0][:6] == ("Group", "Kind", "Result", "Confidence", "Evidence", "Role")
    body = partial[1:]
    assert {r[1] for r in body} == {"One-to-many"} and {r[0] for r in body} <= {"P001", "P002"}
    wholes = [r for r in body if r[5] == "Whole"]
    assert len(wholes) == len({r[0] for r in body}) and all(r[5] in ("Whole", "Part") for r in body)
    supports = {r[0]: r[4] for r in body}
    assert "Shared name" in supports.values()                                           # Globex = Globex ach + Globex wire
    gl = list(wb["GL"].iter_rows(values_only=True))[1:]
    assert {r[5] for r in gl} >= {"Matched - full"} and any(str(r[5]).startswith("Matched - partial") for r in gl)
