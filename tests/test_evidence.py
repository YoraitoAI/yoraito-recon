"""Tests for yoraito-recon evidence export."""

import sys
import json
import zipfile
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.storage import ReconStore
from yoraito_recon.evidence import generate_evidence_pack, generate_report
from yoraito_recon.models import Source, SourceType, Transaction


def _setup_store(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    source = Source(id="src_a", name="GL", type=SourceType.GL, record_count=2)
    store.save_source(source)
    txns = [
        Transaction(id="t1", source_id="src_a", date="2026-01-15", amount=1000.0, reference="INV-001", vendor="Acme"),
        Transaction(id="t2", source_id="src_a", date="2026-01-16", amount=500.0, reference="INV-002", vendor="Beta"),
    ]
    store.save_transactions(txns)
    return store


def test_generate_report(tmp_path):
    store = _setup_store(tmp_path)
    report = generate_report(store)
    store.close()
    assert "RECONCILIATION REPORT" in report
    assert "GL" in report
    assert "Total transactions: 2" in report


def test_generate_evidence_pack(tmp_path):
    store = _setup_store(tmp_path)
    zip_path = generate_evidence_pack(store, str(tmp_path / "evidence"))
    store.close()
    assert Path(zip_path).exists()
    assert zip_path.endswith(".zip")
    with zipfile.ZipFile(zip_path) as zf:
        assert "evidence.json" in zf.namelist()
        assert "README.txt" in zf.namelist()
        data = json.loads(zf.read("evidence.json"))
        assert data["summary"]["total_transactions"] == 2
        assert "integrity" in data
