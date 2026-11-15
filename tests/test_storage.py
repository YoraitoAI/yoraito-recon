"""Tests for yoraito-recon storage."""

import sys
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.storage import ReconStore
from yoraito_recon.models import Source, SourceType, Transaction, MatchGroup, MatchGroupMember, Exception_, ExceptionType, MatchType


def test_save_and_get_source(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    source = Source(id="src1", name="GL", type=SourceType.GL, record_count=5)
    store.save_source(source)
    sources = store.get_sources()
    assert len(sources) == 1
    assert sources[0]["name"] == "GL"
    store.close()


def test_save_and_get_transactions(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    source = Source(id="src1", name="GL", type=SourceType.GL, record_count=2)
    store.save_source(source)
    txns = [
        Transaction(id="t1", source_id="src1", date="2026-01-15", amount=1000.0, reference="INV-001"),
        Transaction(id="t2", source_id="src1", date="2026-01-16", amount=500.0, reference="INV-002"),
    ]
    store.save_transactions(txns)
    result = store.get_transactions("src1")
    assert len(result) == 2
    store.close()


def test_save_and_get_match_groups(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    group = MatchGroup(id="mg1", match_type=MatchType.EXACT, confidence=1.0, members=[
        MatchGroupMember(transaction_id="t1", source_id="src1"),
        MatchGroupMember(transaction_id="t2", source_id="src2"),
    ])
    store.save_match_groups([group])
    groups = store.get_match_groups()
    assert len(groups) == 1
    assert len(groups[0]["members"]) == 2
    store.close()


def test_save_and_get_exceptions(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    exc = Exception_(id="e1", transaction_id="t1", source_id="src1", type=ExceptionType.UNMATCHED, reason="No match")
    store.save_exceptions([exc])
    exceptions = store.get_exceptions()
    assert len(exceptions) == 1
    assert exceptions[0]["reason"] == "No match"
    store.close()


def test_query(tmp_path):
    store = ReconStore(str(tmp_path / "test.duckdb"))
    source = Source(id="src1", name="GL", type=SourceType.GL, record_count=0)
    store.save_source(source)
    result = store.query("SELECT name FROM sources")
    assert result[0]["name"] == "GL"
    store.close()
