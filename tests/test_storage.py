"""Tests for yoraito-recon storage."""

import pytest

from yoraito_recon.storage import ReconStore, default_db_path
from yoraito_recon.models import (
    Source, SourceType, Transaction, MatchGroup, MatchGroupMember, Exception_, ExceptionType, MatchType,
)


def _store(tmp_path):
    return ReconStore(str(tmp_path / "test.duckdb"))


def test_save_and_get_source(tmp_path):
    store = _store(tmp_path)
    store.save_source(Source(id="src1", name="GL", type=SourceType.GL, record_count=5))
    sources = store.get_sources()
    assert len(sources) == 1 and sources[0]["name"] == "GL"
    store.close()


def test_save_source_twice_replaces(tmp_path):
    with _store(tmp_path) as store:
        store.save_source(Source(id="s", name="old", type=SourceType.GL))
        store.save_source(Source(id="s", name="new", type=SourceType.BANK, imported_at="2026-01-01T10:00:00"))
        (s,) = store.get_sources()
        assert s["name"] == "new" and s["type"] == "bank"
        assert s["imported_at"].startswith("2026-01-01")  # timestamps come back as ISO strings


def test_save_and_get_transactions(tmp_path):
    with _store(tmp_path) as store:
        store.save_source(Source(id="src1", name="GL", type=SourceType.GL, record_count=2))
        store.save_transactions([
            Transaction(id="t1", source_id="src1", date="2026-01-15", amount=1000.0, reference="INV-001",
                        raw_data={"a": "1"}),
            Transaction(id="t2", source_id="src1", date="2026-01-16", amount=500.0, reference="INV-002"),
        ])
        result = store.get_transactions("src1")
        assert len(result) == 2
        assert result[0]["raw_data"] == {"a": "1"}  # JSON column is decoded


def test_save_transactions_is_atomic(tmp_path):
    """A bad row rolls back the whole batch."""
    with _store(tmp_path) as store:
        good = Transaction(id="t1", source_id="s", date="2026-01-01", amount=1.0)
        bad = Transaction(id="t2", source_id="s", date="2026-01-01", amount="not-a-number")  # type: ignore[arg-type]
        with pytest.raises(Exception):
            store.save_transactions([good, bad])
        assert store.get_transactions() == []


def test_save_and_get_match_groups(tmp_path):
    with _store(tmp_path) as store:
        group = MatchGroup(id="mg1", match_type=MatchType.EXACT, confidence=1.0,
                           match_criteria={"reference": True}, members=[
            MatchGroupMember(transaction_id="t1", source_id="src1"),
            MatchGroupMember(transaction_id="t2", source_id="src2"),
        ])
        store.save_match_groups([group])
        (g,) = store.get_match_groups()
        assert len(g["members"]) == 2
        assert g["match_criteria"] == {"reference": True}


def test_save_and_get_exceptions(tmp_path):
    with _store(tmp_path) as store:
        store.save_exceptions([Exception_(id="e1", transaction_id="t1", source_id="src1",
                                          type=ExceptionType.UNMATCHED, reason="No match",
                                          suggested_matches=["t9"])])
        (e,) = store.get_exceptions()
        assert e["reason"] == "No match"
        assert e["suggested_matches"] == ["t9"]


def test_resolve_dismiss_and_reopen_exception(tmp_path):
    with _store(tmp_path) as store:
        store.save_exceptions([Exception_(id="e1", transaction_id="t1", source_id="s", type=ExceptionType.UNMATCHED)])
        assert store.resolve_exception("e1", "resolved", "paid by cheque", "alice") is True
        e = store.get_exception("e1")
        assert (e["status"], e["resolution"], e["resolved_by"]) == ("resolved", "paid by cheque", "alice")
        assert e["resolved_at"]
        assert store.get_exceptions("open") == []
        assert store.resolve_exception("e1", "dismissed", "duplicate") is True
        assert store.get_exception("e1")["status"] == "dismissed"
        assert store.resolve_exception("e1", "open") is True
        e = store.get_exception("e1")
        assert e["status"] == "open" and e["resolution"] is None and e["resolved_at"] is None


def test_resolve_exception_rejects_bad_status_and_unknown_id(tmp_path):
    with _store(tmp_path) as store:
        with pytest.raises(ValueError):
            store.resolve_exception("e1", "banana")
        assert store.resolve_exception("missing", "resolved") is False


def test_clear_results_keeps_sources(tmp_path):
    with _store(tmp_path) as store:
        store.save_source(Source(id="s", name="S", type=SourceType.GL))
        store.save_match_groups([MatchGroup(id="g", match_type=MatchType.EXACT, confidence=1.0,
                                            members=[MatchGroupMember("t", "s")])])
        store.save_exceptions([Exception_(id="e", transaction_id="t", source_id="s", type=ExceptionType.UNMATCHED)])
        store.save_run("r1", "2026-01-01T00:00:00", {}, {})
        store.clear_results()
        assert store.get_match_groups() == [] and store.get_exceptions() == [] and store.get_last_run() is None
        assert len(store.get_sources()) == 1


def test_delete_source_removes_its_transactions_and_results(tmp_path):
    with _store(tmp_path) as store:
        for sid in ("a", "b"):
            store.save_source(Source(id=sid, name=sid, type=SourceType.GL))
            store.save_transactions([Transaction(id=f"t_{sid}", source_id=sid, date="2026-01-01", amount=1.0)])
        store.save_exceptions([Exception_(id="e", transaction_id="t_a", source_id="a", type=ExceptionType.UNMATCHED)])
        assert store.delete_source("a") is True
        assert [s["id"] for s in store.get_sources()] == ["b"]
        assert [t["id"] for t in store.get_transactions()] == ["t_b"]
        assert store.get_exceptions() == []
        assert store.delete_source("a") is False


def test_reset_all(tmp_path):
    with _store(tmp_path) as store:
        store.save_source(Source(id="s", name="S", type=SourceType.GL))
        store.save_transactions([Transaction(id="t", source_id="s", date="2026-01-01", amount=1.0)])
        store.reset_all()
        assert store.get_sources() == [] and store.get_transactions() == []


def test_query(tmp_path):
    with _store(tmp_path) as store:
        store.save_source(Source(id="src1", name="GL", type=SourceType.GL, record_count=0))
        assert store.query("SELECT name FROM sources")[0]["name"] == "GL"


def test_db_path_comes_from_env_var(tmp_path, monkeypatch):
    target = tmp_path / "nested" / "custom.duckdb"
    monkeypatch.setenv("YORAITO_DB_PATH", str(target))
    assert default_db_path() == str(target)
    with ReconStore() as store:
        store.save_source(Source(id="s", name="S", type=SourceType.GL))
    assert target.exists()
