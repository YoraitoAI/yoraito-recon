"""Tests for yoraito-recon MCP server."""

import sys
import asyncio
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.mcp_server import mcp


def test_list_tools():
    async def main():
        tools = await mcp.list_tools()
        names = [t.name for t in tools]
        assert "recon_ingest" in names
        assert "recon_match" in names
        assert "recon_exceptions" in names
        assert "recon_summary" in names
        assert "recon_suggest_columns" in names
        assert "recon_explain_exception" in names
        assert "recon_detect_anomalies" in names
        assert "recon_generate_rules" in names
        assert len(names) == 9
    asyncio.run(main())


def test_recon_summary():
    async def main():
        result = await mcp.call_tool("recon_summary", {})
        assert result is not None
    asyncio.run(main())
