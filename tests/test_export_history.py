"""Tests for the Excel workbook, the reconciliation history, and their web/CLI/MCP surfaces."""

import asyncio
import io
import json

import pytest
from openpyxl import load_workbook

from yoraito_recon import workflow
from yoraito_recon.cli import main
from yoraito_recon.export import build_workbook, workbook_filename
from yoraito_recon.mcp_server import mcp
from yoraito_recon.storage import ReconStore
from test_web import client, seed, upload


def sheet_rows(data: bytes, name: str) -> list[tuple]:
    return list(load_workbook(io.BytesIO(data))[name].iter_rows(values_only=True))


@pytest.fixture
def store(tmp_path, gl_file, bank_file):
    with ReconStore(str(tmp_path / "t.duckdb")) as s:
        workflow.ingest_file(s, gl_file, "gl", "GL")
        workflow.ingest_file(s, bank_file, "bank", "Bank")
        yield s


# -- Excel ---------------------------------------------------------------

def test_workbook_has_the_expected_sheets_and_content(store):
    workflow.run_reconciliation(store, name="October rec")
    _, data = workflow.build_excel(store)
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["Summary", "To review", "Differences", "Full matches", "Partial matches", "GL", "Bank"]

    summary = {r[0]: r[1] for r in sheet_rows(data, "Summary") if r[0]}
    assert summary["October rec"] is None and summary["Transactions compared"].startswith("6 ")
    assert summary["Full matches"].startswith("2 group(s)") and summary["No counterpart anywhere"].startswith("2 ")
    assert summary["Status"].startswith("REVIEW NEEDED - 2 item(s)")
    assert summary["Sign handling"] == "Signs must agree"

    matches = sheet_rows(data, "Full matches")
    assert matches[0][:4] == ("Group", "Type", "Confidence", "File")
    assert {r[1] for r in matches[1:]} == {"Exact", "Fuzzy"}
    assert all((r[9] or 0) == 0 for r in matches[1:])      # no difference across sources in a matched group

    exceptions = sheet_rows(data, "To review")
    assert len(exceptions) == 3 and {r[0] for r in exceptions[1:]} == {"GL", "Bank"} and {r[9] for r in exceptions[1:]} == {"Open"}

    gl = sheet_rows(data, "GL")
    assert gl[0][5] == "Status" and {r[5] for r in gl[1:]} == {"Matched - full", "No counterpart"}


def test_workbook_reflects_resolved_exceptions_and_status(store):
    r = workflow.run_reconciliation(store)
    for e in r["exceptions"]:
        workflow.set_exception_status(store, e["id"], "dismissed", "timing")
    _, data = workflow.build_excel(store)
    summary = {x[0]: x[1] for x in sheet_rows(data, "Summary") if x[0]}
    assert summary["Status"] == "RECONCILED"
    assert {x[5] for x in sheet_rows(data, "GL")[1:]} == {"Matched - full", "Dismissed"}
    assert {x[9] for x in sheet_rows(data, "To review")[1:]} == {"Dismissed"}


def test_workbook_survives_hostile_text(tmp_path):
    results = {
        "sources": [{"id": "s1", "name": "A[1]:*?/\\ very long name that exceeds thirty one chars", "type": "gl",
                     "record_count": 1, "imported_at": ""},
                    {"id": "s2", "name": "A[1]:*?/\\ very long name that exceeds thirty one chars", "type": "bank",
                     "record_count": 1, "imported_at": ""}],
        "summary": {"has_run": True, "params": {}, "open_exceptions": 0, "exceptions": 0, "total_transactions": 2},
        "match_groups": [{"id": "g", "type": "exact", "confidence": 1.0, "criteria": {}, "members": [
            {"id": "t1", "source_id": "s1", "source_name": "A", "date": "2026-01-01", "amount": 5.0, "reference": "=1+1",
             "vendor": "@SUM(A1)", "description": "-cmd|' /C calc'!A0\x00\x07"},
            {"id": "t2", "source_id": "s2", "source_name": "B", "date": "2026-01-01", "amount": 5.0, "reference": "",
             "vendor": "", "description": ""}]}],
        "unmatched": {"s1": [], "s2": []},
        "exceptions": [],
    }
    data = build_workbook(results, name="x" * 300)
    wb = load_workbook(io.BytesIO(data))
    assert len(set(wb.sheetnames)) == len(wb.sheetnames) == 7 and all(len(n) <= 31 for n in wb.sheetnames)
    cell = wb["Full matches"]["F2"]
    assert cell.value == "=1+1" and cell.data_type == "s"         # text, not a formula
    assert wb["Full matches"]["G2"].data_type == "s"


def test_workbook_filename_is_safe():
    assert workbook_filename("Oct / bank: rec?", "2026-11-17T09:05:11") == "reconciliation_Oct-bank-rec_20261117-0905.xlsx"
    assert workbook_filename("", None).startswith("reconciliation_reconciliation_")


def test_export_before_any_run_is_a_clear_error(store):
    with pytest.raises(workflow.ReconError, match="run matching first"):
        workflow.build_excel(store)


def test_three_way_workbook_has_a_sheet_per_source(tmp_path, gl_file, bank_file):
    sub = tmp_path / "sub.csv"
    sub.write_text("Date,Reference,Vendor,Amount\n2026-10-01,INV-1001,Acme Corp,1250.00\n")
    with ReconStore(str(tmp_path / "t3.duckdb")) as s:
        workflow.ingest_file(s, gl_file, "gl", "GL")
        workflow.ingest_file(s, bank_file, "bank", "Bank")
        workflow.ingest_file(s, sub, "subledger", "Sub")
        workflow.run_reconciliation(s)
        _, data = workflow.build_excel(s)
    assert load_workbook(io.BytesIO(data)).sheetnames == ["Summary", "To review", "Differences", "Full matches", "Partial matches", "GL", "Bank", "Sub"]
    three = [r for r in sheet_rows(data, "Full matches")[1:] if r[0] == "F001"]
    assert len(three) == 3


# -- history -------------------------------------------------------------

def test_every_run_is_recorded_with_files_and_settings(store):
    workflow.run_reconciliation(store, name="My rec")
    [h] = workflow.list_history(store)
    assert h["name"] == "My rec" and h["total_transactions"] == 6 and h["match_rate"] == pytest.approx(66.7)
    assert [s["file_name"] for s in h["sources"]] == ["gl.csv", "bank.csv"]
    assert h["params"] == {"amount_tolerance": 0.01, "date_tolerance_days": 3, "vendor_threshold": 0.8, "ignore_sign": False,
                         "engine": "rules", "min_probability": 0.7, "totals_tolerance_pct": 0.1}


def test_identical_rerun_updates_the_entry_but_new_settings_add_one(store):
    workflow.run_reconciliation(store, name="first")
    workflow.run_reconciliation(store)
    assert len(workflow.list_history(store)) == 1
    assert workflow.list_history(store)[0]["name"] == "first"       # name is kept
    workflow.run_reconciliation(store, date_tolerance_days=15)
    entries = workflow.list_history(store)
    assert len(entries) == 2 and entries[0]["params"]["date_tolerance_days"] == 15   # newest first


def test_history_default_name_comes_from_the_files(store):
    workflow.run_reconciliation(store)
    assert workflow.list_history(store)[0]["name"] == "GL vs Bank"


def test_history_snapshot_is_independent_of_later_changes(store):
    workflow.run_reconciliation(store)
    hid = workflow.list_history(store)[0]["id"]
    store.reset_all(include_history=False)
    assert store.get_sources() == [] and len(workflow.list_history(store)) == 1
    entry = workflow.get_history_entry(store, hid)
    assert entry["snapshot"]["summary"]["total_transactions"] == 6
    _, data = workflow.build_excel(store, hid)             # the Excel can be re-downloaded after the data is gone
    assert load_workbook(io.BytesIO(data)).sheetnames[:3] == ["Summary", "To review", "Differences"]
    store.reset_all()                                      # default also clears history
    assert workflow.list_history(store) == []


def test_resolving_an_exception_updates_the_saved_history(store):
    r = workflow.run_reconciliation(store)
    hid = workflow.list_history(store)[0]["id"]
    workflow.set_exception_status(store, r["exceptions"][0]["id"], "resolved", "paid by cheque")
    entry = workflow.get_history_entry(store, hid)
    assert entry["open_exceptions"] == 1 and entry["snapshot"]["summary"]["open_exceptions"] == 1
    saved = next(e for e in entry["snapshot"]["exceptions"] if e["id"] == r["exceptions"][0]["id"])
    assert saved["status"] == "resolved" and saved["resolution"] == "paid by cheque"


def test_history_rename_delete_and_errors(store):
    workflow.run_reconciliation(store)
    hid = workflow.list_history(store)[0]["id"]
    assert workflow.rename_history_entry(store, hid, "  Renamed  ")["name"] == "Renamed"
    with pytest.raises(workflow.ReconError):
        workflow.rename_history_entry(store, hid, "   ")
    with pytest.raises(workflow.ReconError):
        workflow.get_history_entry(store, "nope")
    workflow.delete_history_entry(store, hid)
    with pytest.raises(workflow.ReconError):
        workflow.delete_history_entry(store, hid)


def test_run_requires_data_in_every_source(tmp_path, gl_file):
    empty = tmp_path / "empty.csv"
    empty.write_text("Date,Amount,Reference\n")
    with ReconStore(str(tmp_path / "e.duckdb")) as s:
        workflow.ingest_file(s, gl_file, "gl", "GL")
        with pytest.raises(workflow.ReconError):
            workflow.ingest_file(s, empty, "bank", "Empty")      # an empty file is rejected at ingest...
        assert len(s.get_sources()) == 1


def test_exception_reasons_use_names_not_internal_ids(store):
    r = workflow.run_reconciliation(store)
    for e in r["exceptions"]:
        assert "txn_src_" not in e["reason"] and "src_gl_" not in e["reason"] and "src_bank_" not in e["reason"]


# -- web ------------------------------------------------------------------

def test_web_excel_download_and_history_flow():
    seed()
    assert client.get("/api/export/excel").status_code == 400                    # nothing run yet
    assert client.get("/api/history").json() == {"history": []}

    r = client.post("/api/match", data={"name": "Web run", "ignore_sign": "true", "date_tolerance": "5"})
    assert r.status_code == 200 and r.json()["summary"]["params"]["ignore_sign"] is True

    x = client.get("/api/export/excel")
    assert x.status_code == 200 and "spreadsheetml" in x.headers["content-type"]
    assert "attachment" in x.headers["content-disposition"] and ".xlsx" in x.headers["content-disposition"]
    assert load_workbook(io.BytesIO(x.content)).sheetnames[:3] == ["Summary", "To review", "Differences"]

    [h] = client.get("/api/history").json()["history"]
    assert h["name"] == "Web run" and h["params"]["date_tolerance_days"] == 5
    detail = client.get(f"/api/history/{h['id']}").json()
    assert detail["results"]["summary"]["total_transactions"] == 6 and "snapshot" not in detail
    assert client.get(f"/api/history/{h['id']}/excel").status_code == 200
    assert client.post(f"/api/history/{h['id']}/rename", data={"name": "Renamed"}).json()["name"] == "Renamed"
    assert client.get("/api/history/missing").status_code == 400
    assert client.delete(f"/api/history/{h['id']}").status_code == 200
    assert client.delete(f"/api/history/{h['id']}").status_code == 400


def test_web_reset_keeps_history_unless_asked():
    seed(); client.post("/api/match")
    assert client.post("/api/reset", data={"confirm": "yes"}).json() == {"reset": True, "history_deleted": False}
    assert client.get("/api/sources").json()["sources"] == [] and len(client.get("/api/history").json()["history"]) == 1
    assert client.post("/api/reset", data={"confirm": "yes", "include_history": "yes"}).json()["history_deleted"] is True
    assert client.get("/api/history").json()["history"] == []


def test_web_delete_all_history():
    seed(); client.post("/api/match"); client.post("/api/match", data={"date_tolerance": "9"})
    assert len(client.get("/api/history").json()["history"]) == 2
    assert client.delete("/api/history").json() == {"deleted": 2}


def test_ui_has_both_pages_and_the_excel_download():
    page = client.get("/").text + client.get("/static/app.js").text
    for needle in ("#/reconcile", "#/history", "/api/export/excel", "/api/history", "Download reconciliation sheet",
                   'id="engine"', "/api/engine", "/api/duplicates", "Possible duplicates"):
        assert needle in page


# -- CLI / MCP -------------------------------------------------------------

def test_cli_excel_history_and_ignore_sign(capsys, gl_file, bank_file, tmp_path):
    db = str(tmp_path / "cli.duckdb")
    main(["ingest", str(gl_file), "--type", "gl", "--source-name", "GL", "--db", db])
    main(["ingest", str(bank_file), "--type", "bank", "--source-name", "Bank", "--db", db])
    capsys.readouterr()
    assert main(["excel", "--db", db]) == 1                                  # nothing run yet
    assert "run matching first" in capsys.readouterr().err
    assert main(["match", "--ignore-sign", "--name", "CLI run", "--db", db]) == 0
    out_file = tmp_path / "rec.xlsx"
    assert main(["excel", "--out", str(out_file), "--db", db]) == 0
    assert load_workbook(out_file).sheetnames[:3] == ["Summary", "To review", "Differences"]
    capsys.readouterr()
    assert main(["history", "--db", db]) == 0
    out = capsys.readouterr().out
    assert "CLI run" in out and "gl.csv" in out
    hid = out.split()[0]
    assert main(["excel", "--history-id", hid, "--out", str(tmp_path / "h.xlsx"), "--db", db]) == 0
    assert main(["history", "--delete", hid, "--db", db]) == 0
    assert main(["history", "--delete", hid, "--db", db]) == 1


def call(name, args=None):
    async def run():
        return (await mcp.call_tool(name, args or {})).content[0].text
    return json.loads(asyncio.run(run()))


def test_mcp_history_and_excel_tools(gl_file, bank_file, tmp_path):
    call("recon_ingest", {"file_path": str(gl_file), "source_type": "gl", "source_name": "GL"})
    call("recon_ingest", {"file_path": str(bank_file), "source_type": "bank", "source_name": "Bank"})
    assert "error" in call("recon_export_excel", {"out_path": str(tmp_path / "x.xlsx")})        # not run yet
    call("recon_match", {"ignore_sign": True})
    [h] = call("recon_history")
    assert h["params"]["ignore_sign"] is True
    out = tmp_path / "mcp.xlsx"
    assert call("recon_export_excel", {"out_path": str(out)})["written"] == str(out)
    assert load_workbook(out).sheetnames[0] == "Summary"
    assert "error" in call("recon_export_excel", {"out_path": str(tmp_path / "x.xlsx"), "history_id": "nope"})


# -- "only compare the dates every file covers" (a ledger of many months against one month of bank statement) --------

def test_period_scope_leaves_out_months_the_other_file_does_not_cover(tmp_path):
    ledger = tmp_path / "ledger.csv"
    bank = tmp_path / "bank.csv"
    ledger.write_text("Date,Amount,Reference,Name\n"
                      "2025-03-10,100,REF-MAR-0001,Mar sale\n"       # March: the bank file has nothing for it
                      "2025-04-10,200,REF-APR-0002,Apr sale\n"
                      "2025-04-20,300,REF-APR-0003,Apr sale 2\n"
                      "2025-05-05,400,REF-MAY-0004,May sale\n", encoding="utf-8")   # May: nothing either
    bank.write_text("Date,Amount,Reference,Name\n"
                    "2025-04-10,200,REF-APR-0002,Apr sale\n"
                    "2025-04-20,300,REF-APR-0003,Apr sale 2\n", encoding="utf-8")
    with ReconStore(str(tmp_path / "p.duckdb")) as s:
        workflow.ingest_file(s, ledger, "gl", "Ledger")
        workflow.ingest_file(s, bank, "bank", "Bank")
        everything = workflow.run_reconciliation(s)["summary"]
        assert everything["exceptions"] == 2                                  # March and May show up as exceptions
        scoped = workflow.run_reconciliation(s, period_scope=True)
        assert scoped["summary"]["exceptions"] == 0 and scoped["summary"]["matched_transactions"] == 4
        assert scoped["summary"]["out_of_scope"] == 2
        assert any("were not compared" in n for n in scoped["summary"]["notes"])
        _, data = workflow.build_excel(s)
        summary = {r[0]: r[1] for r in sheet_rows(data, "Summary") if r[0]}
        assert summary["Dates compared"].startswith("Only the dates every file covers")
        assert len(workflow.list_history(s)) == 2                             # different settings = a separate history entry


def test_batch_rows_made_of_already_paired_items_are_not_reported_as_differences():
    from yoraito_recon.workflow import _drop_batches_already_matched
    paired = {f"a{i}" for i in range(10)}
    fake = {"key": "2025-05-20", "a_ids": [f"a{i}" for i in range(9)] + ["x1"], "b_ids": ["b1"], "status": "a_higher",
            "a_total": 100.0, "b_total": 90.0}      # 9 of 10 paired
    real = {"key": "2025-05-21", "a_ids": ["x2", "x3", "x4"], "b_ids": ["b2"], "status": "balanced",
            "a_total": 50.0, "b_total": 50.0}                           # none paired
    out = _drop_batches_already_matched([{"kind": "settlement", "rows": [fake, real], "summary": {}},
                                         {"kind": "settlement", "rows": [fake], "summary": {}},
                                         {"kind": "reference", "rows": [fake], "summary": {}}], paired)
    assert [l["kind"] for l in out] == ["settlement", "reference"]          # the link with only a fake batch row disappears
    assert [r["key"] for r in out[0]["rows"]] == ["2025-05-21"]
    assert out[1]["rows"] == [fake]                                         # reference links (deal totals) are untouched
