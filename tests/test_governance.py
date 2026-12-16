"""Reliability checks, sign-off + audit trail, exception comments, clarification queries and the dashboard."""

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from yoraito_recon import cli, signoff, workflow
from yoraito_recon.dashboard import build_dashboard
from yoraito_recon.queries import build_queries
from yoraito_recon.reliability import aging_buckets, materiality, run_battery, source_stats
from yoraito_recon.storage import ReconStore
from yoraito_recon.web.app import app
from conftest import BANK_CSV, GL_CSV

client = TestClient(app)


# -- synthetic results ------------------------------------------------------------------------------------------

def txn(i, sid, name, date="2026-11-01", amount=100.0):
    return {"id": f"{sid}_{i}", "source_id": sid, "source_name": name, "date": date, "amount": amount,
            "reference": f"R{i}", "vendor": "V", "description": ""}


def make(matched=10, open_=0, date="2026-11-01", open_date="2026-11-10", open_amount=10.0, group_diff=0.0, conf=1.0,
         dates_b=None, stale=False, ran_at="2026-11-20T10:00:00", input_checks=None):
    a = [txn(i, "A", "Ledger", date, 100.0) for i in range(matched)]
    b = [txn(i, "B", "Bank", dates_b or date, 100.0 + (group_diff if i == 0 else 0.0)) for i in range(matched)]
    groups = [{"id": f"g{i}", "type": "exact", "confidence": conf, "criteria": {}, "members": [a[i], b[i]]} for i in range(matched)]
    exc = [{"id": f"exc_A_o{i}", "type": "unmatched", "status": "open", "reason": "", "confidence": 0.0, "resolution": None,
            "transaction": txn(f"o{i}", "A", "Ledger", open_date, open_amount), "suggested": []} for i in range(open_)]
    return {
        "sources": [{"id": "A", "name": "Ledger", "type": "gl", "record_count": matched + open_},
                    {"id": "B", "name": "Bank", "type": "bank", "record_count": matched}],
        "summary": {"has_run": True, "stale": stale, "ran_at": ran_at, "total_transactions": 2 * matched + open_,
                    "params": {"amount_tolerance": 0.01, "ignore_sign": False}, "checks": input_checks or []},
        "match_groups": groups, "unmatched": {"A": [e["transaction"] for e in exc], "B": []},
        "out_of_scope": {"A": [], "B": []}, "exceptions": exc, "totals": [],
    }


def checks(results):
    battery = run_battery(results)
    return battery, {c["id"]: c for c in battery["checks"]}


# -- the battery -------------------------------------------------------------------------------------------------

def test_clean_reconciliation_passes_every_check_and_opens_the_gate():
    battery, by = checks(make())
    assert battery["gate_open"] and battery["critical"] == 0 and battery["fail"] == 0 and battery["warn"] == 0
    assert battery["pass"] == battery["total"] == 8
    assert all(c["severity"] == "info" for c in by.values())


def test_no_run_means_no_checks_and_a_closed_gate():
    battery = run_battery({"summary": {"has_run": False}})
    assert battery["has_run"] is False and battery["gate_open"] is False and battery["checks"] == []


def test_stale_results_are_critical():
    battery, by = checks(make(stale=True))
    assert by["fresh"]["status"] == "fail" and by["fresh"]["severity"] == "critical" and not battery["gate_open"]


def test_files_with_no_shared_dates_are_critical():
    battery, by = checks(make(dates_b="2027-03-01"))
    assert by["period_overlap"]["status"] == "fail" and not battery["gate_open"]
    assert "share no dates" in by["period_overlap"]["detail"]


def test_a_group_that_does_not_balance_is_critical_and_named():
    battery, by = checks(make(group_diff=5.0))
    assert by["group_balance"]["status"] == "fail" and by["group_balance"]["severity"] == "critical"
    assert by["group_balance"]["values"]["groups"][0]["group"] == "G001"
    assert by["group_balance"]["values"]["groups"][0]["difference"] == 5.0
    assert not battery["gate_open"]


def test_group_within_tolerance_still_balances():
    _, by = checks(make(group_diff=0.01))
    assert by["group_balance"]["status"] == "pass"


@pytest.mark.parametrize("open_, status, gate", [(2, "pass", True), (3, "warn", True), (10, "fail", False)])
def test_open_ratio_thresholds(open_, status, gate):
    battery, by = checks(make(open_=open_))
    assert by["open_ratio"]["status"] == status and battery["gate_open"] is gate


def test_low_confidence_matches_warn():
    _, by = checks(make(conf=0.5))
    assert by["low_confidence"]["status"] == "warn"


def test_material_open_items_warn_with_the_biggest_first():
    results = make(open_=1, open_amount=200.0)
    assert materiality(results) == round(max(s["gross"] for s in source_stats(results)) * 0.05, 2)
    _, by = checks(results)
    assert by["materiality"]["status"] == "warn" and by["materiality"]["values"]["items"][0]["amount"] == 200.0


def test_ageing_buckets_are_measured_from_the_run_date():
    results = make(open_=1, open_date="2026-08-01", ran_at="2026-11-20T10:00:00")      # 111 days
    buckets = {b["label"]: b for b in aging_buckets(results)}
    assert buckets["90+ days"]["count"] == 1 and buckets["0-30 days"]["count"] == 0
    _, by = checks(results)
    assert by["aging"]["status"] == "warn"
    fresh = {b["label"]: b["count"] for b in aging_buckets(make(open_=1, open_date="2026-11-15"))}
    assert fresh["0-30 days"] == 1


def test_undated_open_items_get_their_own_bucket():
    assert aging_buckets(make(open_=1, open_date=""))[-1]["label"] == "undated"


def test_a_poorly_matched_file_is_flagged():
    results = make(matched=2, open_=10, open_amount=1.0)
    _, by = checks(results)
    assert by["source_coverage"]["status"] == "warn" and "Ledger" in by["source_coverage"]["detail"]


def test_input_checks_from_the_run_are_carried_into_the_battery():
    battery, by = checks(make(input_checks=[{"check": "'Bank' running balance", "status": "warn", "detail": "1 day off"},
                                            {"check": "'GL' duplicate rows", "status": "ok", "detail": "none"}]))
    assert by["input:0"]["status"] == "warn" and by["input:1"]["status"] == "pass" and battery["total"] == 10


# -- real runs ---------------------------------------------------------------------------------------------------

@pytest.fixture
def store(gl_file, bank_file):
    with ReconStore() as s:
        workflow.ingest_file(s, gl_file, "gl", "GL")
        workflow.ingest_file(s, bank_file, "bank", "Bank")
        yield s


def run(store, **kw):
    return workflow.run_reconciliation(store, **kw)


def dismiss_all(store, who="Asha"):
    for e in store.get_exceptions(status="open"):
        workflow.set_exception_status(store, e["id"], "dismissed", "timing difference", who)


def test_real_run_has_a_critical_gate_until_the_open_items_are_reviewed(store):
    run(store)
    b = workflow.get_checks(store)
    assert b["has_run"] and b["critical"] == 1 and not b["gate_open"]
    assert "Open items" in b["blockers"][0]
    dismiss_all(store)
    assert workflow.get_checks(store)["gate_open"]


def test_checks_before_any_run_say_so(store):
    assert workflow.get_checks(store)["has_run"] is False


def test_checks_for_a_saved_run_use_its_snapshot(store):
    run(store)
    hid = signoff.live_history_id(store)
    assert workflow.get_checks(store, hid)["total"] == workflow.get_checks(store)["total"]
    with pytest.raises(workflow.ReconError):
        workflow.get_checks(store, "rec_nope")


# -- sign-off ----------------------------------------------------------------------------------------------------

def test_cannot_approve_through_a_critical_failure(store):
    run(store)
    with pytest.raises(workflow.ReconError, match="critical check fails"):
        signoff.act(store, "approve", "Ben", "looks fine")
    assert signoff.get_signoff(store)["status"] == "pending"


def test_full_lifecycle_with_names_comments_and_audit(store):
    run(store)
    dismiss_all(store)
    assert signoff.get_signoff(store)["can"] == {"submit": True, "approve": True, "reject": False, "reopen": False}
    assert signoff.act(store, "submit", "Asha")["status"] == "submitted"
    done = signoff.act(store, "approve", "Ben")
    assert done["status"] == "approved" and done["prepared_by"] == "Asha" and done["reviewed_by"] == "Ben" and done["four_eyes"] is True
    actions = [a["action"] for a in signoff.audit_trail(store, done["history_id"])]
    assert actions[0] == "signoff.approve" and "signoff.submit" in actions and "run" in actions
    approve = next(a for a in signoff.audit_trail(store, done["history_id"]) if a["action"] == "signoff.approve")
    assert approve["actor"] == "Ben" and approve["detail"]["from"] == "submitted" and approve["detail"]["to"] == "approved"


def test_same_person_preparing_and_approving_is_reported_not_forbidden(store):
    run(store)
    dismiss_all(store)
    signoff.act(store, "submit", "Asha")
    assert signoff.act(store, "approve", "asha")["four_eyes"] is False


def test_approving_with_open_items_needs_a_comment(store):
    run(store)
    dismiss_all(store)
    e = store.get_exceptions()[0]
    workflow.set_exception_status(store, e["id"], "open", "", "Asha")      # one item open again: 1/6 = 17% -> warn only
    assert workflow.get_checks(store)["gate_open"]
    with pytest.raises(workflow.ReconError, match="still open"):
        signoff.act(store, "approve", "Ben")
    assert signoff.act(store, "approve", "Ben", "known timing item, clears Monday")["status"] == "approved"


def test_reject_and_reopen_need_a_reason_and_the_right_state(store):
    run(store)
    dismiss_all(store)
    with pytest.raises(workflow.ReconError, match="Only a submitted or approved"):
        signoff.act(store, "reject", "Ben", "no")
    signoff.act(store, "submit", "Asha")
    with pytest.raises(workflow.ReconError, match="needs a comment"):
        signoff.act(store, "reject", "Ben")
    assert signoff.act(store, "reject", "Ben", "bank fees missing")["status"] == "rejected"
    assert signoff.act(store, "submit", "Asha")["status"] == "submitted"            # fixed and resubmitted
    signoff.act(store, "approve", "Ben")
    with pytest.raises(workflow.ReconError, match="add a comment"):
        signoff.act(store, "reopen", "Ben")
    assert signoff.act(store, "reopen", "Ben", "late invoice arrived")["status"] == "pending"
    with pytest.raises(workflow.ReconError, match="Nothing to reopen"):
        signoff.act(store, "reopen", "Ben", "again")


def test_a_name_is_required_and_unknown_actions_are_refused(store):
    run(store)
    with pytest.raises(workflow.ReconError, match="Enter your name"):
        signoff.act(store, "submit", "  ")
    with pytest.raises(workflow.ReconError, match="Unknown action"):
        signoff.act(store, "bless", "Asha")


def test_nothing_to_sign_off_before_a_run(store):
    with pytest.raises(workflow.ReconError, match="Run matching first"):
        signoff.get_signoff(store)


def approved(store):
    run(store)
    dismiss_all(store)
    signoff.act(store, "submit", "Asha")
    return signoff.act(store, "approve", "Ben")["history_id"]


def test_changing_an_exception_after_sign_off_resets_it_and_says_why(store):
    hid = approved(store)
    e = store.get_exceptions()[0]
    workflow.set_exception_status(store, e["id"], "open", "", "Carla")
    s = signoff.get_signoff(store, hid)
    assert s["status"] == "pending" and s["prepared_by"] is None and s["reviewed_by"] is None
    reset = next(a for a in signoff.audit_trail(store, hid) if a["action"] == "signoff.auto_reset")
    assert e["id"] in reset["detail"]["reason"] and reset["detail"]["was_reviewed_by"] == "Ben" and reset["actor"] == "system"


def test_rerunning_the_same_files_and_settings_keeps_the_approval(store):
    hid = approved(store)
    run(store)
    assert signoff.get_signoff(store, hid)["status"] == "approved"


def test_a_run_with_different_results_resets_the_approval(store):
    hid = approved(store)
    run(store, amount_tolerance=0.5, date_tolerance_days=1)          # different settings -> different fingerprint
    # the same history entry only if signature and params match; a new settings entry starts pending
    assert signoff.get_signoff(store, hid)["status"] == "approved"
    assert signoff.get_signoff(store)["status"] == "pending" and signoff.get_signoff(store)["history_id"] != hid


def test_adding_new_files_makes_results_stale_which_blocks_approval(store, tmp_path):
    run(store)
    dismiss_all(store)
    (tmp_path / "x.csv").write_text("Date,Reference,Vendor,Amount\n2026-10-02,INV-9,Zed,10.00\n")
    workflow.ingest_file(store, tmp_path / "x.csv", "subledger", "Sub")
    assert workflow.get_checks(store)["checks"][0]["id"] == "fresh" and workflow.get_checks(store)["checks"][0]["status"] == "fail"
    with pytest.raises(workflow.ReconError, match="no longer describe"):
        signoff.act(store, "approve", "Ben")


def test_non_overlapping_files_cannot_be_approved(tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text("Date,Reference,Vendor,Amount\n2026-01-05,A1,Acme,10.00\n2026-01-06,A2,Acme,20.00\n")
    b.write_text("Date,Reference,Vendor,Amount\n2026-06-05,A1,Acme,10.00\n2026-06-06,A2,Acme,20.00\n")
    with ReconStore() as s:
        workflow.ingest_file(s, a, "gl", "Ledger")
        workflow.ingest_file(s, b, "bank", "Bank")
        run(s, period_scope=False)
        bt = workflow.get_checks(s)
        assert not bt["gate_open"] and any("share no dates" in x for x in bt["blockers"])
        with pytest.raises(workflow.ReconError, match="share no dates"):
            signoff.act(s, "approve", "Ben", "trying anyway")


# -- audit trail and persistence ---------------------------------------------------------------------------------

def test_resolving_and_reopening_are_audited_with_the_note_and_the_person(store):
    run(store)
    e = store.get_exceptions()[0]
    workflow.set_exception_status(store, e["id"], "resolved", "paid by cheque", "Dana")
    workflow.set_exception_status(store, e["id"], "open", "", "Dana")
    trail = [a for a in store.get_audit() if a["target_id"] == e["id"]]
    assert [a["action"] for a in trail] == ["exception.reopened", "exception.resolved"]
    assert trail[1]["actor"] == "Dana" and trail[1]["detail"]["note"] == "paid by cheque" and trail[1]["detail"]["to"] == "resolved"


def test_new_reconciliation_keeps_governance_but_a_full_reset_clears_it(store):
    hid = approved(store)
    store.reset_all(include_history=False)                 # what "New reconciliation" does
    assert store.get_signoff(hid)["status"] == "approved" and store.get_audit(hid)
    store.reset_all(include_history=True)
    assert store.get_signoff(hid) is None and store.get_audit() == []


def test_deleting_a_saved_run_removes_its_signoff(store):
    hid = approved(store)
    workflow.delete_history_entry(store, hid)
    assert store.get_signoff(hid) is None


def test_audit_entries_are_listed_newest_first_and_limited(store):
    run(store)
    for _ in range(3):
        run(store)
    assert len(store.get_audit(limit=2)) == 2
    assert store.get_audit()[0]["at"] >= store.get_audit()[-1]["at"]


# -- comments ----------------------------------------------------------------------------------------------------

def test_exception_comments_are_append_only_threads_with_counts(store):
    run(store)
    e = store.get_exceptions()[0]["id"]
    signoff.add_comment(store, e, "Asha", "Called the bank")
    signoff.add_comment(store, e, "Ben", "Cheque cleared Friday")
    thread = signoff.list_comments(store, e)
    assert [c["author"] for c in thread] == ["Asha", "Ben"] and thread[1]["comment"] == "Cheque cleared Friday"
    assert store.comment_counts() == {e: 2}
    assert any(a["action"] == "exception.comment" and a["actor"] == "Asha" for a in store.get_audit())


def test_comment_validation(store):
    run(store)
    e = store.get_exceptions()[0]["id"]
    with pytest.raises(workflow.ReconError, match="empty"):
        signoff.add_comment(store, e, "Asha", "   ")
    with pytest.raises(workflow.ReconError, match="Enter your name"):
        signoff.add_comment(store, e, "", "hello")
    with pytest.raises(workflow.ReconError, match="not found"):
        signoff.add_comment(store, "exc_missing", "Asha", "hello")


def test_comment_on_an_item_listed_without_a_stored_exception(store):
    run(store)
    txn_id = store.get_transactions()[0]["id"]
    assert signoff.add_comment(store, f"auto_{txn_id}", "Asha", "note")["exception_id"] == f"auto_{txn_id}"


# -- clarification queries ---------------------------------------------------------------------------------------

def test_queries_group_open_items_by_file_with_priority_and_a_message(store):
    run(store)
    q = workflow.get_queries(store)
    assert q["has_run"] and q["total_open"] == 2 and {g["owner"] for g in q["groups"]} == {"GL", "Bank"}
    gl = next(g for g in q["groups"] if g["owner"] == "GL")
    assert gl["items"][0]["amount"] == 310.0 and "no counterpart" in gl["items"][0]["question"]
    assert gl["subject"].startswith("Reconciliation query: 1 item(s) in 'GL'") and "310.00" in gl["body"]
    assert all(i["priority"] in ("high", "medium", "low") for g in q["groups"] for i in g["items"])


def test_resolved_items_are_not_asked_about(store):
    run(store)
    dismiss_all(store)
    assert workflow.get_queries(store)["groups"] == []


def test_queries_before_a_run(store):
    assert workflow.get_queries(store) == {"has_run": False, "total_open": 0, "groups": [], "ai_used": False}


def test_old_or_large_items_are_high_priority():
    results = make(open_=2, open_date="2026-08-01")
    results["exceptions"][1]["transaction"]["date"] = "2026-11-18"
    results["exceptions"][1]["transaction"]["amount"] = 1.0
    items = build_queries(results)["groups"][0]["items"]
    assert items[0]["priority"] == "high" and items[0]["age_days"] > 60 and items[1]["priority"] == "low"


def test_polish_is_off_without_an_ai_provider(store):
    run(store)
    q = workflow.get_queries(store, polish=True)
    assert q["ai_used"] is False and "Hello," in q["groups"][0]["body"]


def test_polish_uses_the_ai_only_if_every_amount_survives(store, monkeypatch):
    run(store)
    from yoraito_recon import llm
    monkeypatch.setattr(llm, "get_llm_call", lambda: (lambda system, prompt: prompt.replace("Hello,", "Dear team,")))
    q = workflow.get_queries(store, polish=True)
    assert q["ai_used"] is True and q["groups"][0]["body"].startswith("Dear team,")
    monkeypatch.setattr(llm, "get_llm_call", lambda: (lambda system, prompt: "All good, nothing to see."))   # drops the numbers
    q = workflow.get_queries(store, polish=True)
    assert q["ai_used"] is False and q["groups"][0]["body"].startswith("Hello,")
    monkeypatch.setattr(llm, "get_llm_call", lambda: (lambda system, prompt: 1 / 0))
    assert workflow.get_queries(store, polish=True)["ai_used"] is False


# -- dashboard ---------------------------------------------------------------------------------------------------

def test_dashboard_before_any_run_is_empty_but_valid():
    with ReconStore() as s:
        d = build_dashboard(s)
    assert d == {"has_run": False, "sources": 0, "trend": [], "recent_runs": [], "activity": []}


def test_dashboard_numbers_agree_with_the_results(store):
    r = run(store)
    d = build_dashboard(store)
    k = d["kpis"]
    assert d["has_run"] and k["transactions"] == r["summary"]["total_transactions"] == 6
    assert k["open_items"] == 2 and k["reconciled_rate"] == r["summary"]["reconciled_rate"]
    assert k["open_amount"] == round(310.0 + 333.33, 2)
    assert {s["name"] for s in d["by_source"]} == {"GL", "Bank"} and sum(s["open"] for s in d["by_source"]) == 2
    assert sum(b["count"] for b in d["aging"]) == 2 and sum(b["count"] for b in d["open_by_type"]) == 2
    assert d["checks"]["critical"] == 1 and d["signoff"]["status"] == "pending"
    assert len(d["trend"]) == 1 and d["trend"][0]["rate"] == k["reconciled_rate"]
    assert d["recent_runs"][0]["signoff"] == "pending" and d["activity"][0]["action"] == "run"


def test_dashboard_trend_grows_with_saved_runs_and_shows_signoff(store):
    approved(store)
    run(store, amount_tolerance=0.5)
    d = build_dashboard(store)
    assert len(d["trend"]) == 2 and {r["signoff"] for r in d["recent_runs"]} == {"approved", "pending"}


# -- web API -----------------------------------------------------------------------------------------------------

def upload(name, content, source_type, source_name):
    r = client.post("/api/ingest", data={"source_type": source_type, "source_name": source_name},
                    files={"file": (name, io.BytesIO(content.encode()), "text/csv")})
    assert r.status_code == 200


def seed_web():
    upload("gl.csv", GL_CSV, "gl", "GL")
    upload("bank.csv", BANK_CSV, "bank", "Bank")
    assert client.post("/api/match").status_code == 200


def test_web_endpoints_before_any_run():
    assert client.get("/api/dashboard").json()["has_run"] is False
    assert client.get("/api/checks").json()["has_run"] is False
    assert client.get("/api/queries").json()["groups"] == []
    assert client.get("/api/signoff").status_code == 400
    assert client.get("/api/audit").json() == {"audit": []}


def test_web_checks_signoff_and_audit_flow():
    seed_web()
    b = client.get("/api/checks").json()
    assert b["has_run"] and not b["gate_open"] and b["checks"][0]["id"] == "fresh"
    assert client.post("/api/signoff", data={"action": "approve", "reviewer": "Ben"}).status_code == 400
    so = client.get("/api/signoff").json()
    assert so["status"] == "pending" and so["can"]["submit"] and not so["can"]["approve"] and so["open_items"] == 2
    for e in client.get("/api/results").json()["exceptions"]:
        assert client.post(f"/api/exceptions/{e['id']}/resolve", data={"status": "dismissed", "resolution": "timing", "actor": "Asha"}).status_code == 200
    assert client.post("/api/signoff", data={"action": "submit", "reviewer": "Asha"}).json()["status"] == "submitted"
    done = client.post("/api/signoff", data={"action": "approve", "reviewer": "Ben", "comment": "ok"}).json()
    assert done["status"] == "approved" and done["four_eyes"] is True
    audit = client.get("/api/audit", params={"history_id": done["history_id"]}).json()["audit"]
    assert [a["action"] for a in audit][:2] == ["signoff.approve", "signoff.submit"]
    assert client.get("/api/signoff", params={"history_id": done["history_id"]}).json()["status"] == "approved"
    assert client.get("/api/checks", params={"history_id": "rec_nope"}).status_code == 400
    assert client.get("/api/dashboard").json()["signoff"]["status"] == "approved"


def test_web_resolve_records_who_did_it():
    seed_web()
    e = client.get("/api/results").json()["exceptions"][0]
    client.post(f"/api/exceptions/{e['id']}/resolve", data={"status": "resolved", "resolution": "paid", "actor": "Dana"})
    assert client.get("/api/audit").json()["audit"][0]["actor"] == "Dana"
    again = client.post(f"/api/exceptions/{e['id']}/resolve", data={"status": "open"})
    assert again.status_code == 200 and client.get("/api/audit").json()["audit"][0]["actor"] == "user"


def test_web_comments_and_queries():
    seed_web()
    e = client.get("/api/results").json()["exceptions"][0]["id"]
    assert client.post(f"/api/exceptions/{e}/comments", data={"comment": "chasing", "author": "Asha"}).status_code == 200
    assert client.post(f"/api/exceptions/{e}/comments", data={"comment": "x", "author": ""}).status_code == 400
    assert client.get(f"/api/exceptions/{e}/comments").json()["comments"][0]["comment"] == "chasing"
    assert client.get("/api/comments/counts").json()["counts"] == {e: 1}
    q = client.get("/api/queries").json()
    assert q["total_open"] == 2 and q["groups"][0]["body"].startswith("Hello,")
    assert client.get("/api/queries", params={"ai": "true"}).json()["ai_used"] is False


def test_the_page_wires_up_the_new_screens():
    html = client.get("/").text + client.get("/static/app.js").text      # the page's script lives in app.js
    for needle in ("#/dashboard", "/api/dashboard", "/api/checks", "/api/signoff", "/api/queries", "/api/audit",
                   "checksTab", "signoffTab", "queriesTab", "/api/comments/counts"):
        assert needle in html, needle


# -- evidence pack, CLI, MCP -------------------------------------------------------------------------------------

def test_evidence_pack_carries_checks_signoff_and_audit(store, tmp_path):
    approved(store)
    from yoraito_recon.evidence import generate_evidence_pack
    path = generate_evidence_pack(store, str(tmp_path / "ev"))
    with zipfile.ZipFile(path) as z:
        review = json.loads(z.read("evidence.json"))["review"]
    assert review["signoff"]["status"] == "approved" and review["checks"]["gate_open"] is True
    assert {"run", "signoff.submit", "signoff.approve"} <= {a["action"] for a in review["audit_trail"]}


def test_cli_checks_exit_code_reflects_the_gate(gl_file, bank_file, capsys):
    assert cli.main(["checks"]) == 1                                  # nothing run yet
    assert cli.main(["ingest", str(gl_file), "--type", "gl", "--source-name", "GL"]) == 0
    assert cli.main(["ingest", str(bank_file), "--type", "bank", "--source-name", "Bank"]) == 0
    assert cli.main(["match"]) == 0
    capsys.readouterr()
    assert cli.main(["checks"]) == 2
    out = capsys.readouterr().out
    assert "[FAIL] (critical)" in out and "Sign-off gate: CLOSED" in out


def test_cli_signoff_audit_queries_and_dashboard(gl_file, bank_file, capsys):
    for args in (["ingest", str(gl_file), "--type", "gl", "--source-name", "GL"],
                 ["ingest", str(bank_file), "--type", "bank", "--source-name", "Bank"], ["match"]):
        assert cli.main(args) == 0
    capsys.readouterr()
    assert cli.main(["signoff", "approve", "--by", "Ben"]) == 1       # gate closed -> error exit
    assert "critical check fails" in capsys.readouterr().err
    assert cli.main(["signoff", "submit", "--by", "Asha"]) == 0
    out = capsys.readouterr().out
    assert "SUBMITTED" in out and "prepared by: Asha" in out and "gate CLOSED" in out
    assert cli.main(["audit"]) == 0 and "signoff.submit" in capsys.readouterr().out
    assert cli.main(["queries"]) == 0 and "Subject: Reconciliation query" in capsys.readouterr().out
    assert cli.main(["dashboard"]) == 0 and "Reconciled" in capsys.readouterr().out
    assert cli.main(["signoff"]) == 0 and "SUBMITTED" in capsys.readouterr().out


def test_mcp_tools_are_read_only_except_submit_for_review(store):
    from test_mcp import call
    run(store)
    assert json.loads(call("recon_checks"))["has_run"] is True
    assert json.loads(call("recon_dashboard"))["kpis"]["open_items"] == 2
    assert json.loads(call("recon_queries"))["total_open"] == 2
    assert json.loads(call("recon_signoff_status"))["status"] == "pending"
    sub = json.loads(call("recon_submit_for_review", {"comment": "ready"}))
    assert sub["status"] == "submitted" and sub["prepared_by"] == "mcp-agent"
    assert "error" in json.loads(call("recon_checks", {"history_id": "rec_nope"}))
    from yoraito_recon.mcp_server import mcp
    import asyncio
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert not {n for n in names if "approve" in n or "reject" in n}        # approving is a human decision
