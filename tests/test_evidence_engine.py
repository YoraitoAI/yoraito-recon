"""Evidence rules of the engine: amount-only coincidences are rejected, chunked / part payments are found by name,
spelling variants of names count, statements must tie out, and same-name-different-ID cases are hinted."""

import csv
import random
import shutil
from datetime import date, timedelta
from pathlib import Path

from yoraito_recon import workflow
from yoraito_recon.checks import statement_tie_out
from yoraito_recon.matching import run_matching_nway
from yoraito_recon.models import Transaction
from yoraito_recon.storage import ReconStore

SCENARIO = Path(__file__).resolve().parent.parent / "samples" / "scenarios" / "8-razorpay-three-way"
FILES = [("bookings.csv", "gl", "Bookings"), ("razorpay.csv", "processor", "Razorpay"), ("bank.csv", "bank", "Bank")]


def run(tmp_path, edit_bank=None, edit_razorpay=None):
    work = tmp_path / "w"
    shutil.copytree(SCENARIO, work)
    for name, fn in (("bank.csv", edit_bank), ("razorpay.csv", edit_razorpay)):
        if fn:
            rows = list(csv.reader(open(work / name, encoding="utf-8")))
            csv.writer(open(work / name, "w", newline="", encoding="utf-8")).writerows(fn(rows))
    with ReconStore(str(tmp_path / "t.duckdb")) as store:
        for name, kind, label in FILES:
            workflow.ingest_file(store, work / name, kind, label)
        return workflow.run_reconciliation(store)


def residual(results):
    return next(l for l in results["totals"] if l["kind"] == "residual")


# -- amount-only coincidences --------------------------------------------------------

def test_amount_only_partial_matches_are_dropped_when_chance_produces_them_too():
    rng = random.Random(4)
    start = date(2026, 3, 1)
    gl = [Transaction(id=f"g{i}", source_id="GL", date=(start + timedelta(days=rng.randrange(40))).isoformat(),
                      amount=float(rng.choice([1000, 1500, 2000, 2500, 3000, 5000]))) for i in range(150)]
    bank = [Transaction(id=f"b{i}", source_id="BK", date=(start + timedelta(days=rng.randrange(40))).isoformat(),
                        amount=float(rng.choice([500, 1000, 1500, 2000, 2500]))) for i in range(300)]
    notes: list[str] = []
    groups, _ = run_matching_nway([gl, bank], notes=notes)
    assert not [g for g in groups if g.match_criteria.get("support") == "none"]
    assert any("were NOT used" in n and "coincidence" in n for n in notes)


def test_partial_matches_supported_by_an_id_are_never_dropped():
    gl = [Transaction(id=f"g{i}", source_id="GL", date="2026-03-02", amount=3000.0, reference=f"INV-{i}") for i in range(8)]
    bank = [Transaction(id=f"b{i}{k}", source_id="BK", date="2026-03-03", amount=1500.0, reference=f"INV-{i}")
            for i in range(8) for k in range(2)]
    groups, _ = run_matching_nway([gl, bank])
    assert len(groups) == 8 and all(g.match_criteria.get("support") == "reference" for g in groups)


# -- direct payments by name: chunks, part payments, spelling --------------------------------

def test_balance_paid_in_chunks_and_a_part_payment_are_found_by_name(tmp_path):
    def chunks(rows):
        out = []
        for r in rows:
            if len(r) > 5 and r[1].startswith("NEFT-IRA CHATTERJEE"):          # 100,000 paid as 60,000 + 40,000
                out += [r[:5] + ["60,000.00"] + r[6:], [r[0], "IMPS-IRA CHATTERJEE-SECOND PART", "", r[3], "", "40,000.00", r[6]]]
            elif len(r) > 5 and r[1].startswith("IMPS-TARA BHAT"):        # pays 50,000 of 90,000
                out.append(r[:5] + ["50,000.00"] + r[6:])
            else:
                out.append(r)
        return out
    rows = {r["key"]: r for r in residual(run(tmp_path, edit_bank=chunks))["rows"]}
    neha, priya = rows["910000000003"], rows["910000000005"]
    assert neha["payment"] == "chunks" and neha["b_count"] == 2 and neha["status"] == "balanced"
    assert priya["payment"] == "part" and priya["status"] == "a_higher" and priya["difference"] == 40000.0


def test_spelling_variants_of_a_name_still_match(tmp_path):
    def misspell(rows):
        return [[c.replace("IRA CHATTERJEE", "IRA CHATTERJEA") for c in r] for r in rows]
    rows = {r["key"]: r for r in residual(run(tmp_path, edit_bank=misspell))["rows"]}
    assert rows["910000000003"]["status"] == "balanced"


def test_same_amount_with_a_different_name_is_not_a_direct_payment(tmp_path):
    def rename(rows):
        return [[c.replace("IRA CHATTERJEE", "OM PRAKASH").replace("TARA BHAT", "LATA SINGH") for c in r] for r in rows]
    results = run(tmp_path, edit_bank=rename)
    assert "residual" not in [l["kind"] for l in results["totals"]]
    assert results["summary"]["no_counterpart"] >= 2                     # those credits now have no counterpart


# -- hints and checks --------------------------------------------------------------------------

def test_payment_under_another_id_with_the_same_name_is_hinted(tmp_path):
    def same_name(rows):
        return [[c.replace("Unknown Customer", "Mira Kulkarni") for c in r] for r in rows]
    ref = next(l for l in run(tmp_path, edit_razorpay=same_name)["totals"] if l["kind"] == "reference")
    row = {r["key"]: r for r in ref["rows"]}["910000000099"]
    assert row["status"] == "only_b" and "910000000007" in row.get("hint", "")


def test_statement_tie_out_passes_and_detects_a_missing_row(tmp_path):
    with ReconStore(str(tmp_path / "s.duckdb")) as store:
        workflow.ingest_file(store, SCENARIO / "bank.csv", "bank", "Bank")
        rows = store.get_transactions()
    ok = statement_tie_out("Bank", rows)
    assert ok["status"] == "ok" and "ties out to the cent" in ok["detail"]
    broken = [r for r in rows if not r["description"].startswith("UPI-AIRLINE")]       # drop a withdrawal mid-statement
    assert statement_tie_out("Bank", broken)["status"] == "warn"
    assert statement_tie_out("Bank", [r for r in rows][:1]) is None


def test_checks_and_coverage_are_in_the_results(tmp_path):
    s = run(tmp_path)["summary"]
    assert {c["status"] for c in s["checks"]} == {"ok"} and any("running balance" in c["check"] for c in s["checks"])
    assert s["with_counterpart"] == s["total_transactions"] == 30 and s["no_counterpart"] == 0 and s["to_review"] == 0
    # one overpaid deal, one payment for an ID not in the bookings, one short settlement - same count as the sheet
    assert s["differences"] == 3 and sum(s["differences_by_kind"].values()) == 3


def test_to_review_lists_every_item_without_a_counterpart_even_for_an_older_saved_run(tmp_path):
    def rename(rows):
        return [[c.replace("IRA CHATTERJEE", "OM PRAKASH") for c in r] for r in rows]
    work = tmp_path / "w"
    shutil.copytree(SCENARIO, work)
    rows = list(csv.reader(open(work / "bank.csv", encoding="utf-8")))
    csv.writer(open(work / "bank.csv", "w", newline="", encoding="utf-8")).writerows(rename(rows))
    with ReconStore(str(tmp_path / "o.duckdb")) as store:
        for name, kind, label in FILES:
            workflow.ingest_file(store, work / name, kind, label)
        workflow.run_reconciliation(store)
        for e in store.get_exceptions():          # simulate a run saved by an older version that dropped its exceptions
            store.conn.execute("DELETE FROM exceptions WHERE id = ?", [e["id"]])
        res = workflow.get_results(store)
    s = res["summary"]
    assert s["no_counterpart"] >= 1 and s["to_review"] == s["no_counterpart"] == len(res["exceptions"])


def test_upload_order_does_not_change_the_result(tmp_path):
    """The booking side of a link is decided by structure (fewer rows), never by which file was uploaded first."""
    seen = set()
    for n, order in enumerate(([0, 1, 2], [1, 2, 0], [2, 1, 0], [1, 0, 2])):
        work = tmp_path / f"w{n}"
        shutil.copytree(SCENARIO, work)
        with ReconStore(str(tmp_path / f"o{n}.duckdb")) as store:
            for i in order:
                name, kind, label = FILES[i]
                workflow.ingest_file(store, work / name, kind, label)
            res = workflow.run_reconciliation(store)
        s = res["summary"]
        seen.add((s["with_counterpart"], s["no_counterpart"], s["differences"], tuple(sorted(l["kind"] for l in res["totals"]))))
    assert len(seen) == 1
