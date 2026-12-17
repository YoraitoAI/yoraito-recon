"""The chat's read-only data tools: they must agree with the engine's own results, respect their limits, and never write."""

import io
import json

import pytest
from fastapi.testclient import TestClient

from yoraito_recon import chat_tools
from yoraito_recon.storage import ReconStore
from yoraito_recon.web.app import app
from conftest import GL_CSV, BANK_CSV

client = TestClient(app)


def ingest(name, content, typ, source_name):
    r = client.post("/api/ingest", data={"source_type": typ, "source_name": source_name},
                    files={"file": (name, io.BytesIO(content.encode()), "text/csv")})
    assert r.status_code == 200, r.text


@pytest.fixture
def seeded():
    ingest("gl.csv", GL_CSV, "gl", "GL")
    ingest("bank.csv", BANK_CSV, "bank", "Bank")
    assert client.post("/api/match").status_code == 200
    with ReconStore() as store:
        yield chat_tools.Toolbox(store), store


def truth(store):
    from yoraito_recon.workflow import get_results
    return get_results(store)


def test_open_items_agree_with_the_engine(seeded):
    box, store = seeded
    res = truth(store)
    open_ex = [e for e in res["exceptions"] if e["status"] == "open"]
    out = box.run("list_open_items", {})
    assert out["total"] == len(open_ex) and out["total"] > 0
    assert out["total_value"] == round(sum(abs(e["transaction"]["amount"]) for e in open_ex), 2)
    amounts = [abs(i["amount"]) for i in out["items"]]
    assert amounts == sorted(amounts, reverse=True)                              # largest first by default
    assert {i["reference"] for i in out["items"]} <= {e["transaction"]["reference"] for e in open_ex}


def test_open_item_filters(seeded):
    box, _ = seeded
    everything = box.run("list_open_items", {"limit": 25})
    biggest = everything["items"][0]
    only_big = box.run("list_open_items", {"min_amount": abs(biggest["amount"])})
    assert only_big["total"] >= 1 and all(abs(i["amount"]) >= abs(biggest["amount"]) for i in only_big["items"])
    bank_only = box.run("list_open_items", {"file": "bank"})
    assert all(i["file"] == "Bank" for i in bank_only["items"])
    assert box.run("list_open_items", {"kind": "unmatched"})["total"] <= everything["total"]
    assert box.run("list_open_items", {"limit": 1})["shown"] == 1
    assert box.run("list_open_items", {"status": "resolved"})["total"] == 0


def test_search_by_reference_amount_and_name(seeded):
    box, _ = seeded
    by_ref = box.run("search_transactions", {"query": "INV-1001"})
    assert by_ref["total"] >= 1 and all(t["state"] == "matched" for t in by_ref["transactions"])
    assert {t["file"] for t in by_ref["transactions"]} == {"GL", "Bank"}          # the pair, one from each file
    for amount_text in ("4800", "4,800.00", "4800.00"):
        assert box.run("search_transactions", {"query": amount_text})["total"] >= 1, amount_text
    assert box.run("search_transactions", {"query": "acme"})["total"] >= 1
    unmatched = box.run("search_transactions", {"query": "333.33"})
    assert unmatched["transactions"][0]["state"] == "open"
    assert box.run("search_transactions", {"query": "no-such-thing"})["total"] == 0
    assert "error" in box.run("search_transactions", {"query": "  "})


def test_match_groups(seeded):
    box, store = seeded
    res = truth(store)
    out = box.run("get_match_groups", {})
    assert out["total"] == len(res["match_groups"])
    assert all(g["members"] for g in out["groups"])
    one = out["groups"][0]
    assert box.run("get_match_groups", {"type": one["type"]})["total"] == out["by_type"][one["type"]]
    assert box.run("get_match_groups", {"query": one["members"][0]["reference"] or one["members"][0]["name"]})["total"] >= 1


def test_checks_and_saved_runs_and_help(seeded):
    box, _ = seeded
    checks = box.run("get_checks", {})
    assert checks["passed"] + checks["warnings"] + checks["failed"] == len(checks["checks"])
    assert {"check", "status", "severity", "detail"} <= set(checks["checks"][0])
    runs = box.run("list_saved_runs", {})
    assert runs["total"] == 1 and runs["runs"][0]["sign_off"] == "pending"
    help_ = box.run("search_help", {"query": "what is a partial match"})
    assert any("Match types" in s["title"] for s in help_["sections"])
    assert box.run("search_help", {"query": "capital of france"})["sections"] == []


def test_before_matching_is_run():
    ingest("gl.csv", GL_CSV, "gl", "GL")
    with ReconStore() as store:
        box = chat_tools.Toolbox(store)
        for name in ("list_open_items", "get_match_groups", "get_checks"):
            assert "error" in box.run(name, {}), name
        assert box.run("search_transactions", {"query": "INV-1001"})["total"] == 1
        assert box.run("search_transactions", {"query": "INV-1001"})["transactions"][0]["state"] == "no result yet"


def test_bad_calls_come_back_as_errors_not_exceptions(seeded):
    box, _ = seeded
    assert "Unknown tool" in box.run("drop_table", {})["error"]
    assert "Unknown tool" in box.run("__init__", {})["error"]
    assert "Bad arguments" in box.run("list_open_items", {"nonsense": 1})["error"]
    assert "error" in box.run("search_transactions", {})                            # missing required argument
    assert box.run("list_open_items", "not-a-dict") is not None
    assert box.run("list_open_items", {"limit": "many", "min_amount": "lots"})["total"] >= 0


def test_tools_are_read_only(seeded):
    box, store = seeded
    tables = ("sources", "transactions", "match_groups", "match_group_members", "exceptions", "history", "audit_log", "signoffs",
              "exception_comments")
    before = {t: store.query(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables}
    for tool in chat_tools.TOOLS:
        args = {"query": "INV"} if "query" in tool["function"]["parameters"].get("required", []) else {}
        box.run(tool["function"]["name"], args)
    assert {t: store.query(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables} == before


def test_every_tool_spec_has_a_matching_method_and_label():
    for tool in chat_tools.TOOLS:
        name = tool["function"]["name"]
        assert hasattr(chat_tools.Toolbox, "_t_" + name) and name in chat_tools.TOOL_LABELS
        assert tool["function"]["parameters"]["type"] == "object" and tool["function"]["description"]


def test_a_large_result_is_trimmed_to_the_size_cap():
    gl = "Date,Reference,Vendor,Description,Amount\n" + "".join(
        f"2026-10-01,REF-{i:04d},Vendor number {i} with a fairly long name,Some long description text for row {i},{1000 + i}.00\n"
        for i in range(300))
    ingest("gl.csv", gl, "gl", "GL")
    ingest("bank.csv", "Date,Reference,Vendor,Description,Amount\n2026-10-01,B-1,Other,Other,1.00\n", "bank", "Bank")
    assert client.post("/api/match").status_code == 200
    with ReconStore() as store:
        out = chat_tools.Toolbox(store).run("list_open_items", {"limit": 25})
    assert out["total"] >= 250                                     # the true total is still reported
    assert len(json.dumps(out)) <= chat_tools.MAX_RESULT_CHARS and out["shown"] == len(out["items"]) <= 25


def test_figures_helper():
    assert chat_tools.figures("Paid 1,234.50 on 2026-10-01 (68.4%), ref 4800 and 12 items in 2026") == {1234.5, 4800.0}
