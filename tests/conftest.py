"""Shared test setup: every test gets its own throwaway database and no AI provider.

Without this, tests that call ``ReconStore()`` with no path write into the developer's real
``~/.yoraito-recon/data.duckdb``.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("YORAITO_DB_PATH", str(tmp_path / "test-data.duckdb"))
    monkeypatch.setenv("YORAITO_NO_BROWSER", "1")
    for key in list(os.environ):
        if key.startswith("YORAITO_AI_") or key.startswith("OPENROUTER_"):
            monkeypatch.delenv(key)
    yield


GL_CSV = """Date,Reference,Vendor,Description,Amount
2026-10-01,INV-1001,Acme Corp,Office supplies,1250.00
2026-10-03,INV-1002,Globex Inc,Consulting,4800.00
2026-10-12,INV-1006,Wayne Enterprises,Maintenance,310.00
"""

BANK_CSV = """Transaction Date,Narrative,Reference,Amount
10/01/2026,ACME CORP PAYMENT,INV-1001,1250.00
10/04/2026,Globex Inc wire,,4800.00
10/20/2026,Unknown deposit,,333.33
"""


@pytest.fixture
def gl_file(tmp_path):
    p = tmp_path / "gl.csv"
    p.write_text(GL_CSV)
    return p


@pytest.fixture
def bank_file(tmp_path):
    p = tmp_path / "bank.csv"
    p.write_text(BANK_CSV)
    return p
