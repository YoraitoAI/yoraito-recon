"""Tests for yoraito-recon web app (each test runs against its own empty database)."""

import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from yoraito_recon.web.app import app
from conftest import GL_CSV, BANK_CSV

client = TestClient(app)


def upload(name, content, source_type="gl", source_name="", **extra):
    return client.post("/api/ingest", data={"source_type": source_type, "source_name": source_name, **extra},
                       files={"file": (name, io.BytesIO(content.encode()), "text/csv")})


def seed():
    assert upload("gl.csv", GL_CSV, "gl", "GL").status_code == 200
    assert upload("bank.csv", BANK_CSV, "bank", "Bank").status_code == 200


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200 and response.json()["status"] == "ok"


def test_index_page_is_the_new_ui():
    response = client.get("/")
    assert response.status_code == 200
    assert "Yoraito Recon" in response.text and "/static/brand/recon-lockup-paper-transparent.svg" in response.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "/api/results" in script.text and "/api/exceptions/" in script.text
    assert 'id="nav-ai"' in response.text and "/api/ai/settings" in script.text


def test_index_page_runs_under_the_desktop_csp():
    """The desktop shell serves every page with script-src 'self': an inline script never runs there."""
    import re
    html = client.get("/").text
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "inline <script> is blocked by the desktop CSP"
    assert not re.search(r"\son[a-z]+\s*=", html), "inline on...= handlers are blocked by the desktop CSP"
    assert '<script src="/static/app.js"></script>' in html


def test_ingest_and_match():
    a = upload("a.csv", "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n", "gl", "GL")
    assert a.status_code == 200
    body = a.json()
    assert body["record_count"] == 1 and body["columns"]["vendor"] == "Vendor" and body["warnings"] == []
    assert upload("b.csv", "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n", "bank", "Bank").status_code == 200
    res = client.post("/api/match")
    assert res.status_code == 200
    s = res.json()["summary"]
    assert s["match_groups"] == 1 and s["match_rate"] == 100.0


def test_results_shape_is_what_the_ui_reads():
    """The UI (index.html) reads exactly these keys; this pins the API/UI contract."""
    seed()
    r = client.post("/api/match").json()
    assert set(r) == {"sources", "summary", "match_groups", "unmatched", "out_of_scope", "exceptions", "totals"}
    for key in ("has_run", "stale", "sources", "total_transactions", "match_groups", "matched_transactions",
                "unmatched_transactions", "exceptions", "open_exceptions", "match_rate"):
        assert key in r["summary"]
    g = r["match_groups"][0]
    assert {"id", "type", "confidence", "criteria", "members"} <= set(g)
    assert {"source_name", "date", "amount", "reference", "vendor"} <= set(g["members"][0])
    e = r["exceptions"][0]
    assert {"id", "type", "status", "reason", "confidence", "transaction", "suggested", "resolution",
            "resolved_by", "ai_explanation"} <= set(e)
    assert set(r["unmatched"]) == {s["id"] for s in r["sources"]}
    assert client.get("/api/results").json()["summary"] == r["summary"]


def test_match_needs_two_sources():
    upload("gl.csv", GL_CSV)
    res = client.post("/api/match")
    assert res.status_code == 400 and "at least 2" in res.json()["detail"]


def test_exception_resolve_dismiss_reopen_and_persist_across_rematch():
    seed()
    exc_id = client.post("/api/match").json()["exceptions"][0]["id"]
    r = client.post(f"/api/exceptions/{exc_id}/resolve", data={"status": "resolved", "resolution": "paid by cheque"})
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    results = client.get("/api/results").json()
    assert results["summary"]["open_exceptions"] == 1
    again = client.post("/api/match").json()
    assert next(e for e in again["exceptions"] if e["id"] == exc_id)["status"] == "resolved"
    assert client.post(f"/api/exceptions/{exc_id}/resolve", data={"status": "open"}).json()["status"] == "open"
    assert client.post(f"/api/exceptions/{exc_id}/resolve", data={"status": "bogus"}).status_code == 400
    assert client.post("/api/exceptions/nope/resolve", data={"status": "resolved"}).status_code == 400


def test_explain_without_ai():
    seed()
    exc_id = client.post("/api/match").json()["exceptions"][0]["id"]
    r = client.post(f"/api/exceptions/{exc_id}/explain")
    assert r.status_code == 200 and r.json()["ai_used"] is False
    assert client.post("/api/exceptions/nope/explain").status_code == 400


def test_sources_listing_and_delete_clears_results():
    seed()
    client.post("/api/match")
    sources = client.get("/api/sources").json()["sources"]
    assert len(sources) == 2
    assert client.delete(f"/api/sources/{sources[0]['id']}").status_code == 200
    r = client.get("/api/results").json()
    assert len(r["sources"]) == 1 and r["summary"]["has_run"] is False
    assert client.delete("/api/sources/does-not-exist").status_code == 404


def test_stale_flag_when_a_source_is_added_after_matching():
    seed()
    client.post("/api/match")
    upload("third.csv", "Date,Amount,Reference\n2026-10-01,1250.00,INV-1001\n", "subledger")
    assert client.get("/api/results").json()["summary"]["stale"] is True


def test_upload_filename_cannot_escape_scratch_directory():
    res = upload("../../evil.csv", "Date,Amount\n2026-01-01,1.00\n")
    assert res.status_code == 200
    (src,) = client.get("/api/sources").json()["sources"]
    assert src["name"] == "evil"
    from yoraito_recon.storage import ReconStore
    with ReconStore() as store:
        file_path = store.get_sources()[0]["file_path"]
    assert ".." not in Path(file_path).parts and "yoraito-recon-" in file_path


def test_ingest_validation_errors():
    assert upload("x.txt", "hello").status_code == 400
    assert upload("ok.csv", "Date,Amount\n2026-01-01,1\n", source_type="nonsense").status_code == 400
    assert upload("ok.csv", "Date,Amount\n2026-01-01,1\n", column_mapping="not json").status_code == 400


def test_ingest_with_explicit_column_mapping():
    content = "Posted,Money,Who\n2026-01-01,10.00,Acme\n"
    res = upload("weird.csv", content, column_mapping=json.dumps({"date": "Posted", "amount": "Money", "vendor": "Who"}))
    assert res.status_code == 200
    assert res.json()["columns"] == {"date": "Posted", "amount": "Money", "vendor": "Who"}
    assert res.json()["warnings"] == []


def test_report_and_evidence_downloads():
    seed()
    client.post("/api/match")
    report = client.get("/api/report")
    assert report.status_code == 200 and "RECONCILIATION REPORT" in report.text and "attachment" in report.headers["content-disposition"]
    ev = client.get("/api/evidence")
    assert ev.status_code == 200 and ev.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(ev.content)) as zf:
        assert {"evidence.json", "report.txt", "README.txt"} <= set(zf.namelist())
        assert json.loads(zf.read("evidence.json"))["summary"]["total_transactions"] == 6


def test_reset_requires_confirmation():
    seed()
    assert client.post("/api/reset").status_code == 400
    assert len(client.get("/api/sources").json()["sources"]) == 2
    assert client.post("/api/reset", data={"confirm": "yes"}).status_code == 200
    assert client.get("/api/sources").json()["sources"] == []


def test_ai_status_reports_off_by_default():
    r = client.get("/api/ai/status").json()
    assert r["configured"] is False and "AI settings" in r["hint"]


def test_ai_settings_can_be_saved_and_never_return_the_key(tmp_path, monkeypatch):
    r = client.get("/api/ai/settings").json()
    assert r["configured"] is False and r["provider"] is None
    assert client.post("/api/ai/settings", json={"provider": "openai"}).status_code == 400
    saved = client.post("/api/ai/settings", json={"provider": "openai", "api_key": "sk-test-secret", "model": "gpt-4o-mini"})
    assert saved.status_code == 200 and saved.json()["configured"] is True
    assert "sk-test-secret" not in saved.text
    status = client.get("/api/ai/status").json()
    assert status["provider"] == "openai" and status["api_key_saved"] is True and "sk-test-secret" not in str(status)
    from yoraito_recon.llm import get_llm_call
    assert get_llm_call() is not None
    # Saving a different model without a key keeps the saved key; disabling turns AI off.
    again = client.post("/api/ai/settings", json={"provider": "openai", "model": "gpt-4o"}).json()
    assert again["configured"] is True and again["model"] == "gpt-4o"
    off = client.post("/api/ai/settings", json={"provider": "off"}).json()
    assert off["configured"] is False and get_llm_call() is None
    assert client.post("/api/ai/settings", json={"provider": "bogus"}).status_code == 400


def test_ai_settings_supports_local_ollama_without_a_key():
    r = client.post("/api/ai/settings", json={"provider": "ollama", "base_url": "http://localhost:11434/v1", "model": "llama3.2"})
    assert r.status_code == 200 and r.json()["configured"] is True and r.json()["provider"] == "ollama"
    assert client.get("/api/ai/status").json()["base_url"] == "http://localhost:11434/v1"


def test_rejects_non_local_host_header():
    assert client.get("/api/health", headers={"host": "evil.example.com"}).status_code == 400


def test_summary():
    seed()
    client.post("/api/match")
    s = client.get("/api/summary").json()
    assert len(s["sources"]) == 2 and s["match_groups"] == 2


def test_suggest_columns():
    content = "Date,Amount,Reference,Vendor\n2026-01-15,1000.00,INV-001,Acme\n"
    response = client.post("/api/suggest-columns", files={"file": ("test.csv", io.BytesIO(content.encode()), "text/csv")})
    assert response.status_code == 200
    data = response.json()
    assert data["headers"] == ["Date", "Amount", "Reference", "Vendor"]
    assert data["auto_detected"]["date"] == "Date" and data["ai_suggested"] is None


def test_anomalies():
    data = client.get("/api/anomalies").json()
    assert data == {"anomalies": []}
