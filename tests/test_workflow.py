"""Tests for the shared workflow layer."""

import pytest

from yoraito_recon import workflow
from yoraito_recon.storage import ReconStore


@pytest.fixture
def store():
    with ReconStore() as s:
        yield s


def _ingest_both(store, gl_file, bank_file):
    workflow.ingest_file(store, gl_file, "gl", "GL")
    workflow.ingest_file(store, bank_file, "bank", "Bank")


def test_ingest_reports_mapping_and_idempotency(store, gl_file):
    r1 = workflow.ingest_file(store, gl_file, "gl")
    assert r1["record_count"] == 3
    assert r1["columns"]["vendor"] == "Vendor"
    assert r1["already_imported"] is False
    r2 = workflow.ingest_file(store, gl_file, "gl")
    assert r2["already_imported"] is True and r2["source_id"] == r1["source_id"]
    assert len(store.get_sources()) == 1 and len(store.get_transactions()) == 3


def test_ingest_errors_are_reconerror(store, tmp_path):
    with pytest.raises(workflow.ReconError, match="not found"):
        workflow.ingest_file(store, tmp_path / "nope.csv")
    bad = tmp_path / "x.txt"; bad.write_text("hi")
    with pytest.raises(workflow.ReconError, match="Unsupported"):
        workflow.ingest_file(store, bad)
    ok = tmp_path / "ok.csv"; ok.write_text("Date,Amount\n2026-01-01,1\n")
    with pytest.raises(workflow.ReconError, match="source type"):
        workflow.ingest_file(store, ok, "wat")


def test_match_needs_two_sources(store, gl_file):
    workflow.ingest_file(store, gl_file, "gl")
    with pytest.raises(workflow.ReconError, match="at least 2"):
        workflow.run_reconciliation(store)


def test_full_run_end_to_end(store, gl_file, bank_file):
    _ingest_both(store, gl_file, bank_file)
    r = workflow.run_reconciliation(store)
    s = r["summary"]
    # INV-1001 matches exactly (US-format bank date is normalised); Globex matches fuzzily
    assert {g["type"] for g in r["match_groups"]} == {"exact", "fuzzy"}
    assert s["match_groups"] == 2 and s["matched_transactions"] == 4
    assert s["total_transactions"] == 6 and s["match_rate"] == pytest.approx(66.7, abs=0.1)
    assert s["exceptions"] == 2 and s["open_exceptions"] == 2 and not s["stale"]
    # every member carries full transaction details for the UI
    for g in r["match_groups"]:
        for m in g["members"]:
            assert m["date"] and m["amount"] is not None and m["source_name"] in ("GL", "Bank")
    assert sum(len(v) for v in r["unmatched"].values()) == 2


def test_rerun_replaces_results_instead_of_accumulating(store, gl_file, bank_file):
    _ingest_both(store, gl_file, bank_file)
    first = workflow.run_reconciliation(store)
    second = workflow.run_reconciliation(store)
    assert len(second["match_groups"]) == len(first["match_groups"])
    assert len(second["exceptions"]) == len(first["exceptions"])
    assert len(store.get_match_groups()) == len(first["match_groups"])


def test_resolutions_survive_a_rerun(store, gl_file, bank_file):
    _ingest_both(store, gl_file, bank_file)
    r = workflow.run_reconciliation(store)
    exc_id = r["exceptions"][0]["id"]
    workflow.set_exception_status(store, exc_id, "dismissed", "known timing item", "alice")
    r2 = workflow.run_reconciliation(store)
    e = next(x for x in r2["exceptions"] if x["id"] == exc_id)
    assert (e["status"], e["resolution"], e["resolved_by"]) == ("dismissed", "known timing item", "alice")
    assert r2["summary"]["open_exceptions"] == 1


def test_results_before_any_run(store, gl_file):
    workflow.ingest_file(store, gl_file, "gl")
    r = workflow.get_results(store)
    assert r["summary"]["has_run"] is False and r["summary"]["match_rate"] == 0.0
    assert r["unmatched"] == {r["sources"][0]["id"]: []}


def test_results_go_stale_when_a_source_is_added(store, gl_file, bank_file, tmp_path):
    _ingest_both(store, gl_file, bank_file)
    workflow.run_reconciliation(store)
    third = tmp_path / "sub.csv"; third.write_text("Date,Amount,Reference\n2026-10-01,1250.00,INV-1001\n")
    workflow.ingest_file(store, third, "subledger")
    assert workflow.get_results(store)["summary"]["stale"] is True
    assert workflow.run_reconciliation(store)["summary"]["stale"] is False


def test_three_way_run(store, gl_file, bank_file, tmp_path):
    _ingest_both(store, gl_file, bank_file)
    third = tmp_path / "sub.csv"
    third.write_text("Date,Amount,Reference,Customer\n2026-10-01,1250.00,INV-1001,Acme Corp\n")
    workflow.ingest_file(store, third, "subledger", "AR")
    r = workflow.run_reconciliation(store)
    full = [g for g in r["match_groups"] if len(g["members"]) == 3]
    assert len(full) == 1 and full[0]["type"] == "exact"


def test_set_exception_status_errors(store, gl_file, bank_file):
    _ingest_both(store, gl_file, bank_file)
    workflow.run_reconciliation(store)
    with pytest.raises(workflow.ReconError, match="not found"):
        workflow.set_exception_status(store, "nope", "resolved")
    with pytest.raises(workflow.ReconError, match="Invalid status"):
        workflow.set_exception_status(store, store.get_exceptions()[0]["id"], "banana")


def test_invalid_tolerances_rejected(store, gl_file, bank_file):
    _ingest_both(store, gl_file, bank_file)
    with pytest.raises(workflow.ReconError):
        workflow.run_reconciliation(store, vendor_threshold=2)


def test_explain_without_ai_gives_basic_note_and_does_not_save(store, gl_file, bank_file):
    _ingest_both(store, gl_file, bank_file)
    r = workflow.run_reconciliation(store)
    exc_id = r["exceptions"][0]["id"]
    out = workflow.explain(store, exc_id)
    assert out["ai_used"] is False and "No AI available" in out["explanation"]
    assert store.get_exception(exc_id)["ai_explanation"] is None


def test_explain_with_ai_saves_text(store, gl_file, bank_file, monkeypatch):
    import yoraito_recon.ai as ai_mod
    import yoraito_recon.llm as llm_mod
    fake = lambda system, prompt: "It is a timing difference."
    monkeypatch.setattr(ai_mod, "get_llm_call", lambda: fake)
    monkeypatch.setattr(llm_mod, "get_llm_call", lambda: fake)
    _ingest_both(store, gl_file, bank_file)
    exc_id = workflow.run_reconciliation(store)["exceptions"][0]["id"]
    out = workflow.explain(store, exc_id)
    assert out["ai_used"] is True and out["explanation"] == "It is a timing difference."
    assert store.get_exception(exc_id)["ai_explanation"] == "It is a timing difference."
