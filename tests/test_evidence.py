"""Tests for yoraito-recon evidence export."""

import json
import zipfile
from pathlib import Path

from yoraito_recon import workflow
from yoraito_recon.evidence import generate_evidence_pack, generate_report
from yoraito_recon.models import Source, SourceType, Transaction
from yoraito_recon.storage import ReconStore


def _setup_store(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    store.save_source(Source(id="src_a", name="GL", type=SourceType.GL, record_count=2))
    store.save_transactions([
        Transaction(id="t1", source_id="src_a", date="2026-01-15", amount=1000.0, reference="INV-001", vendor="Acme"),
        Transaction(id="t2", source_id="src_a", date="2026-01-16", amount=500.0, reference="INV-002", vendor="Beta"),
    ])
    return store


def test_generate_report_before_matching(tmp_path):
    store = _setup_store(tmp_path)
    report = generate_report(store)
    store.close()
    assert "RECONCILIATION REPORT" in report and "GL" in report
    assert "Total transactions: 2" in report and "Matching has not been run yet." in report


def test_generate_evidence_pack(tmp_path):
    store = _setup_store(tmp_path)
    zip_path = generate_evidence_pack(store, str(tmp_path / "evidence"))
    store.close()
    assert Path(zip_path).exists() and zip_path.endswith(".zip")
    with zipfile.ZipFile(zip_path) as zf:
        assert {"evidence.json", "README.txt", "report.txt"} <= set(zf.namelist())
        data = json.loads(zf.read("evidence.json"))
        assert data["summary"]["total_transactions"] == 2 and "integrity" in data
        assert data["integrity"]["hash"] in zf.read("README.txt").decode()


def test_report_after_matching_lists_matches_exceptions_suggestions_and_resolutions(tmp_path, gl_file, bank_file):
    store = ReconStore(str(tmp_path / "r.duckdb"))
    workflow.ingest_file(store, gl_file, "gl", "GL")
    workflow.ingest_file(store, bank_file, "bank", "Bank")
    r = workflow.run_reconciliation(store)
    exc = r["exceptions"][0]
    workflow.set_exception_status(store, exc["id"], "resolved", "chased with bank", "alice")
    report = generate_report(store)
    store.close()
    assert "Match rate: 66.7%" in report and "Matched transactions: 4" in report
    assert "[exact] confidence 1.00" in report and "[fuzzy]" in report
    assert "GL: 2026-10-01 1,250.00 INV-1001" in report
    assert "No counterpart found" in report
    assert "Resolution (alice): chased with bank" in report
