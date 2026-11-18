"""Aggregate (totals) reconciliation: per-reference and per-settlement-date links, the API and the Excel sheets."""

import io
import time
from pathlib import Path

import pytest
from openpyxl import load_workbook

from yoraito_recon import workflow
from yoraito_recon.matching import PARTIAL_NODE_BUDGET, _find_combination
from yoraito_recon.models import Transaction
from yoraito_recon.storage import ReconStore
from yoraito_recon.totals import compute_totals
from test_web import client

SCENARIO = Path(__file__).resolve().parent.parent / "samples" / "scenarios" / "8-razorpay-three-way"
FILES = [("bookings.csv", "gl", "Bookings"), ("razorpay.csv", "processor", "Razorpay"), ("bank.csv", "bank", "Bank")]


@pytest.fixture
def results(tmp_path):
    with ReconStore(str(tmp_path / "t.duckdb")) as store:
        for name, kind, label in FILES:
            workflow.ingest_file(store, SCENARIO / name, kind, label)
        yield workflow.run_reconciliation(store)


def link(results, kind):
    return next(l for l in results["totals"] if l["kind"] == kind)


def by_key(l):
    return {r["key"]: r for r in l["rows"]}


# -- the sample, hand-checked -----------------------------------------------------

def test_reference_link_payments_per_deal_against_booking_value(results):
    l = link(results, "reference")
    assert (l["a_source"], l["b_source"]) == ("Bookings", "Razorpay")
    s = l["summary"]
    assert (s["balanced"], s["a_higher"], s["b_higher"], s["only_a"], s["only_b"], s["rows"]) == (9, 0, 1, 0, 1, 11)
    rows = by_key(l)
    # 150,000 booked = 50,000 via Razorpay + 100,000 paid directly into the bank (found by name)
    assert rows["910000000003"]["status"] == "balanced" and rows["910000000003"]["direct_paid"] == 100000.0
    assert rows["910000000005"]["status"] == "balanced" and rows["910000000005"]["direct_paid"] == 90000.0   # paid only directly
    # 60,000 booked, 63,700 net (65,000 gross) received: compared on the basis that agrees best
    assert rows["910000000004"]["status"] == "b_higher" and rows["910000000004"]["difference"] == -3700.0
    assert rows["910000000004"]["basis"] == "net" and rows["910000000099"]["status"] == "only_b"
    assert rows["910000000006"]["status"] == "balanced" and rows["910000000006"]["b_count"] == 3             # 3 instalments
    assert "gross" in l["note"]                                                                              # fees excluded


def test_settlement_link_batches_against_bank_credits(results):
    l = link(results, "settlement")
    assert (l["a_source"], l["b_source"]) == ("Razorpay", "Bank") and l["group_column"] == "Settlement Date"
    s = l["summary"]
    assert (s["balanced"], s["a_higher"], s["only_a"], s["only_b"]) == (3, 1, 0, 0)    # the 2 direct payments moved to "residual"
    rows = by_key(l)
    assert rows["2026-06-15"]["status"] == "balanced" and rows["2026-06-15"]["a_total"] == 137200.0
    run = rows["2026-06-17 + 2026-06-22"]                                  # one credit covers Fri + Mon
    assert run["status"] == "balanced" and run["a_count"] == 6 and run["b_total"] == 338100.0
    near = rows["2026-06-23"]
    assert near["status"] == "a_higher" and near["difference"] == 500.0 and near["b_count"] == 1


def test_residual_link_pairs_outstanding_balances_with_direct_bank_payments(results):
    l = link(results, "residual")
    assert l["a_source"] == "Bookings" and l["b_source"] == "Bank" and l["summary"]["balanced"] == 2
    rows = by_key(l)
    neha, priya = rows["910000000003"], rows["910000000005"]
    assert neha["a_total"] == 100000.0 and neha["b_items"][0]["note"].startswith("NEFT-IRA CHATTERJEE")   # 150,000 booked, 50,000 via Razorpay
    assert priya["a_total"] == 90000.0 and priya["b_items"][0]["note"].startswith("IMPS-TARA BHAT")   # nothing via Razorpay
    assert all(r["probability"] >= 0.6 and r["method"] in ("names", "splink") for r in l["rows"])


def test_residual_never_pairs_on_amount_alone(tmp_path):
    """Round amounts recur: a credit with the right amount but a different name is NOT the payment."""
    import csv, shutil
    work = tmp_path / "w"
    shutil.copytree(SCENARIO, work)
    rows = list(csv.reader(open(work / "bank.csv", encoding="utf-8")))
    rows = [[c.replace("IRA CHATTERJEE", "SOMEONE ELSE").replace("TARA BHAT", "ANOTHER PERSON") for c in r] for r in rows]
    csv.writer(open(work / "bank.csv", "w", newline="", encoding="utf-8")).writerows(rows)
    with ReconStore(str(tmp_path / "n.duckdb")) as store:
        for name, kind, label in FILES:
            workflow.ingest_file(store, work / name, kind, label)
        res = workflow.run_reconciliation(store)
    assert "residual" not in [l["kind"] for l in res["totals"]]
    assert link(res, "settlement")["summary"]["only_b"] == 2                  # they stay unexplained credits


def test_totals_travel_with_the_results_history_and_excel(results, tmp_path):
    assert len(results["totals"]) == 3
    with ReconStore(str(tmp_path / "h.duckdb")) as store:
        for name, kind, label in FILES:
            workflow.ingest_file(store, SCENARIO / name, kind, label)
        workflow.run_reconciliation(store, name="rec")
        hid = workflow.list_history(store)[0]["id"]
        assert len(workflow.get_history_entry(store, hid)["snapshot"]["totals"]) == 3
        _, data = workflow.build_excel(store, hid)
    wb = load_workbook(io.BytesIO(data))
    totals_sheets = [n for n in wb.sheetnames if n.startswith("Totals")]
    assert len(totals_sheets) == 3 and len(set(wb.sheetnames)) == len(wb.sheetnames)
    ws = wb[totals_sheets[0]]
    rows = list(ws.iter_rows(values_only=True))
    assert "balanced" in rows[2][0] and rows[4][0] in ("Reference / ID", "Settlement Date")
    assert any(r[7] and "higher" in r[7] for r in rows[5:])


# -- when NOT to produce a link ----------------------------------------------------

def src(i, name):
    return {"id": f"s{i}", "name": name, "type": "gl"}


def txn(i, source, amount, ref="", date="2026-01-05", **extra):
    return {"id": f"t{i}", "source_id": source, "date": date, "amount": amount, "reference": ref, "vendor": "", "description": "",
            "settlement_date": "", "gross_amount": None, **extra}


def test_one_to_one_data_with_few_shared_references_produces_no_links():
    rows = [txn(1, "s1", 10, "INV-1"), txn(2, "s1", 20, "INV-2"), txn(3, "s2", 10, "INV-1"), txn(4, "s2", 20, "INV-2")]
    assert compute_totals([src(1, "A"), src(2, "B")], rows) == []         # only 2 shared keys: transaction matching covers it


def test_settlement_link_is_dropped_when_nothing_reconciles():
    pay = [txn(i, "s1", 100.0 + i, settlement_date="2026-01-08") for i in range(1, 6)]
    bank = [txn(20, "s2", 7777.0, date="2026-01-09")]
    assert compute_totals([src(1, "Processor"), src(2, "Bank")], pay + bank) == []


def test_ignore_sign_compares_absolute_amounts():
    days = [("2026-01-08", (-100.0, -50.0), "2026-01-09", 150.0), ("2026-01-09", (-200.0, -20.0), "2026-01-10", 220.0),
            ("2026-01-12", (-30.0, -70.0), "2026-01-13", 100.0)]
    rows, n = [], 0
    for settle, amounts, bank_date, bank_amount in days:
        for a in amounts:
            n += 1
            rows.append(txn(n, "s1", a, settlement_date=settle))
        n += 1
        rows.append(txn(n, "s2", bank_amount, date=bank_date))
    assert compute_totals([src(1, "P"), src(2, "B")], rows) == []                       # signs differ: nothing reconciles
    links = compute_totals([src(1, "P"), src(2, "B")], rows, ignore_sign=True)
    assert links and links[0]["summary"]["balanced"] == 3


def test_batch_column_is_found_from_the_data_not_from_its_name(tmp_path):
    """Rename every header the old rules looked for: the links and totals must not change."""
    import csv
    renames = {"razorpay.csv": {"Deal ID": "Order Ref", "Settlement Date": "Paid Out On"},
               "bookings.csv": {"deal_id": "crm_key"}}
    work = tmp_path / "renamed"
    work.mkdir()
    for name, mapping in renames.items():
        rows = list(csv.reader(open(SCENARIO / name, encoding="utf-8")))
        rows[0] = [mapping.get(h, h) for h in rows[0]]
        csv.writer(open(work / name, "w", newline="", encoding="utf-8")).writerows(rows)
    (work / "bank.csv").write_bytes((SCENARIO / "bank.csv").read_bytes())
    with ReconStore(str(tmp_path / "r.duckdb")) as store:
        for name, kind, label in FILES:
            info = workflow.ingest_file(store, work / name, kind, label)
        res = workflow.run_reconciliation(store)
    kinds = {l["kind"]: l for l in res["totals"]}
    assert kinds["reference"]["summary"]["balanced"] == 9 and kinds["reference"]["summary"]["rows"] == 11
    s = kinds["settlement"]
    assert s["summary"]["balanced"] == 3 and s["group_column"] == "Paid Out On"            # found, whatever it is called
    assert any("Linked" in n and "Order Ref" in n for n in res["summary"]["notes"])        # and the link is reported


# -- API ---------------------------------------------------------------------------

def test_api_preview_and_totals_end_to_end():
    for name, kind, _ in (FILES[0], FILES[1], FILES[2]):
        data = (SCENARIO / name).read_bytes()
        pv = client.post("/api/preview", data={"source_type": kind}, files={"file": (name, io.BytesIO(data), "text/csv")})
        assert pv.status_code == 200 and pv.json()["stats"]["rows"] > 0
        mapping = pv.json()["mapping"]
        up = client.post("/api/ingest", data={"source_type": kind, "source_name": name, "column_mapping": __import__("json").dumps(mapping)},
                         files={"file": (name, io.BytesIO(data), "text/csv")})
        assert up.status_code == 200
    r = client.post("/api/match").json()
    assert [l["kind"] for l in r["totals"]] == ["reference", "settlement", "residual"]
    assert client.get("/api/results").json()["totals"] == r["totals"]
    assert client.post("/api/preview", data={"source_type": "gl", "column_mapping": "[1]"},
                       files={"file": ("x.csv", io.BytesIO(b"a,b\n1,2"), "text/csv")}).status_code == 400
    assert client.post("/api/preview", data={"source_type": "nope"},
                       files={"file": ("x.csv", io.BytesIO(b"Date,Amount\n2026-01-01,1"), "text/csv")}).status_code == 400


# -- performance guard rails -----------------------------------------------------------

def test_subset_sum_search_is_bounded_on_adversarial_input():
    cands = [Transaction(id=f"c{i}", source_id="s", date="2026-01-01", amount=100.0 + (i % 3) * 0.01) for i in range(25)]
    started = time.time()
    assert _find_combination(777.77, cands, 0.0) is None                  # unreachable target, many look-alikes
    assert time.time() - started < 3 and PARTIAL_NODE_BUDGET <= 50_000


def test_mcp_exposes_totals(tmp_path):
    import asyncio, json
    from yoraito_recon.mcp_server import mcp

    def call(name, args=None):
        async def run():
            return (await mcp.call_tool(name, args or {})).content[0].text
        return json.loads(asyncio.run(run()))

    for name, kind, label in FILES:
        call("recon_ingest", {"file_path": str(SCENARIO / name), "source_type": kind, "source_name": label})
    matched = call("recon_match")
    assert [t["summary"]["rows"] for t in matched["totals"]] == [11, 4, 2]
    attention = call("recon_totals")
    assert [t["rows_total"] for t in attention] == [1, 1, 0]                  # 1 overpaid deal, 1 short settlement
    assert all("a_items" not in r for t in attention for r in t["rows"])
    assert call("recon_totals", {"status": "balanced", "limit": 2})[0]["rows"].__len__() == 2
    assert call("recon_summary")["totals"][0]["title"].endswith("by reference")


def test_partial_matching_rejects_items_with_a_different_id_and_flags_unsupported_groups():
    from yoraito_recon.matching import run_matching_nway
    booking = [Transaction(id="b1", source_id="B", date="2026-01-05", amount=100000.0, reference="DEAL-1", vendor="Nora Fernandes")]
    pays = [Transaction(id="p1", source_id="P", date="2026-01-05", amount=60000.0, reference="DEAL-2", vendor="Other One"),
            Transaction(id="p2", source_id="P", date="2026-01-05", amount=40000.0, reference="DEAL-3", vendor="Other Two")]
    groups, _ = run_matching_nway([booking, pays])
    assert groups == []                                   # two OTHER deals' payments are not parts of DEAL-1
    pays2 = [Transaction(id="p1", source_id="P", date="2026-01-05", amount=60000.0, reference="DEAL-1", vendor="Nora"),
             Transaction(id="p2", source_id="P", date="2026-01-05", amount=40000.0, reference="DEAL-1", vendor="Nora")]
    [g] = run_matching_nway([booking, pays2])[0]
    assert g.match_criteria["support"] == "reference" and g.confidence == 0.85
    bank = [Transaction(id="k1", source_id="K", date="2026-01-05", amount=60000.0, vendor="NEFT FROM SOMEONE"),
            Transaction(id="k2", source_id="K", date="2026-01-05", amount=40000.0, vendor="IMPS FROM ANOTHER")]
    [g] = run_matching_nway([[Transaction(id="b9", source_id="B", date="2026-01-05", amount=100000.0, vendor="Zed Corp")], bank])[0]
    assert g.match_criteria["support"] == "none" and g.confidence == 0.5       # amounts and dates only: flagged
