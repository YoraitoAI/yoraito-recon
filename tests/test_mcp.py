"""Tests for yoraito-recon MCP server.

These call the tools through the MCP server object (as a client would), not just list them -
listing alone previously hid two tools that crashed on every call.
"""

import asyncio
import json

from yoraito_recon.mcp_server import mcp

EXPECTED_TOOLS = {
    "recon_ingest", "recon_match", "recon_exceptions", "recon_summary", "recon_resolve_exception",
    "recon_suggest_columns", "recon_suggest_matches", "recon_explain_exception", "recon_detect_anomalies",
    "recon_generate_rules", "recon_report", "recon_history", "recon_export_excel", "recon_find_duplicates", "recon_totals",
    "recon_checks", "recon_dashboard", "recon_queries", "recon_signoff_status", "recon_submit_for_review",
}


def call(name, args=None):
    async def main():
        result = await mcp.call_tool(name, args or {})
        return result.content[0].text
    return asyncio.run(main())


def test_list_tools_has_every_tool_exactly_once():
    async def main():
        return [t.name for t in await mcp.list_tools()]
    names = asyncio.run(main())
    assert len(names) == len(set(names))
    assert set(names) == EXPECTED_TOOLS


def test_tool_schemas_describe_their_arguments():
    async def main():
        return {t.name: t for t in await mcp.list_tools()}
    tools = asyncio.run(main())
    schema = tools["recon_ingest"].input_schema if hasattr(tools["recon_ingest"], "input_schema") else tools["recon_ingest"].inputSchema
    assert "file_path" in schema["properties"] and "file_path" in schema["required"]


def test_summary_on_empty_database():
    data = json.loads(call("recon_summary"))
    assert data["sources"] == [] and data["has_run"] is False


def test_full_agent_workflow(gl_file, bank_file):
    ing = json.loads(call("recon_ingest", {"file_path": str(gl_file), "source_type": "gl", "source_name": "GL"}))
    assert ing["record_count"] == 3 and "date" in ing["columns"]
    json.loads(call("recon_ingest", {"file_path": str(bank_file), "source_type": "bank", "source_name": "Bank"}))

    matched = json.loads(call("recon_match"))                     # used to raise NameError
    assert matched["summary"]["match_groups"] == 2
    assert matched["match_types"] == {"exact": 1, "fuzzy": 1}

    excs = json.loads(call("recon_exceptions", {"status": "open"}))
    assert len(excs) == 2 and "transaction" in excs[0]

    res = json.loads(call("recon_resolve_exception", {"exception_id": excs[0]["id"], "status": "dismissed",
                                                      "resolution": "timing"}))
    assert res["status"] == "dismissed"
    assert len(json.loads(call("recon_exceptions", {"status": "open"}))) == 1

    assert json.loads(call("recon_generate_rules")) == []          # used to raise AttributeError (AI off -> [])
    assert "RECONCILIATION REPORT" in call("recon_report")
    assert "No AI available" in call("recon_explain_exception", {"exception_id": excs[1]["id"]})
    assert json.loads(call("recon_suggest_matches", {"exception_id": excs[1]["id"]})) == []
    assert json.loads(call("recon_detect_anomalies")) == []


def test_errors_are_returned_as_json_not_raised(tmp_path):
    assert "error" in json.loads(call("recon_ingest", {"file_path": str(tmp_path / "missing.csv")}))
    assert "at least 2" in json.loads(call("recon_match"))["error"]
    assert "error" in json.loads(call("recon_resolve_exception", {"exception_id": "nope"}))
    assert "error" in json.loads(call("recon_suggest_matches", {"exception_id": "nope"}))
    assert "not found" in call("recon_explain_exception", {"exception_id": "nope"}).lower()
