"""Tests for yoraito-recon matching engine."""

import sys
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.models import Transaction, SourceType
from yoraito_recon.matching import (
    exact_match, fuzzy_match, partial_match, run_matching, generate_exceptions,
    _normalize_ref, _vendor_similarity, _date_diff_days,
)


def make_txn(id, source_id, date, amount, ref="", vendor="", desc=""):
    return Transaction(id=id, source_id=source_id, date=date, amount=amount,
                       reference=ref, vendor=vendor, description=desc)


def test_normalize_ref():
    assert _normalize_ref("INV-001") == "inv001"
    assert _normalize_ref("  #123  ") == "123"
    assert _normalize_ref("") == ""


def test_vendor_similarity():
    assert _vendor_similarity("Acme Corp", "Acme Corp") == 1.0
    assert _vendor_similarity("Acme", "Acme Corp") == 0.8
    assert _vendor_similarity("", "Acme") == 0.0


def test_date_diff():
    assert _date_diff_days("2026-01-01", "2026-01-01") == 0
    assert _date_diff_days("2026-01-01", "2026-01-04") == 3
    assert _date_diff_days("2026-01-01", "invalid") == 9999


def test_exact_match_by_reference():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    matches, ua, ub = exact_match(txns_a, txns_b)
    assert len(matches) == 1
    assert matches[0].match_type.value == "exact"
    assert matches[0].confidence == 1.0
    assert len(ua) == 0
    assert len(ub) == 0


def test_exact_match_no_reference():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 1000.0, vendor="Acme")]
    matches, ua, ub = exact_match(txns_a, txns_b)
    assert len(matches) == 0  # no reference, exact match doesn't apply
    assert len(ua) == 1
    assert len(ub) == 1


def test_fuzzy_match_by_amount_date_vendor():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme Corp")]
    txns_b = [make_txn("b1", "src_b", "2026-01-16", 1000.0, vendor="Acme Corporation")]
    matches, ua, ub = fuzzy_match(txns_a, txns_b)
    assert len(matches) == 1
    assert matches[0].match_type.value == "fuzzy"
    assert matches[0].confidence > 0.5


def test_fuzzy_no_match_different_amount():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 2000.0, vendor="Acme")]
    matches, ua, ub = fuzzy_match(txns_a, txns_b)
    assert len(matches) == 0


def test_partial_payment():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [
        make_txn("b1", "src_b", "2026-01-15", 400.0, vendor="Acme"),
        make_txn("b2", "src_b", "2026-01-16", 600.0, vendor="Acme"),
    ]
    matches, ua, ub = partial_match(txns_a, txns_b)
    assert len(matches) == 2
    assert all(m.match_type.value == "partial" for m in matches)


def test_run_matching_all_phases():
    txns_a = [
        make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme"),
        make_txn("a2", "src_a", "2026-01-20", 500.0, vendor="Beta Inc"),
    ]
    txns_b = [
        make_txn("b1", "src_b", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme"),
        make_txn("b2", "src_b", "2026-01-21", 500.0, vendor="Beta Inc"),
        make_txn("b3", "src_b", "2026-01-22", 250.0, vendor="Gamma"),
    ]
    matches, ua, ub = run_matching(txns_a, txns_b)
    assert len(matches) >= 2  # at least exact + fuzzy
    assert len(ub) == 1  # Gamma unmatched


def test_generate_exceptions():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-20", 500.0, vendor="Beta")]
    matches, ua, ub = run_matching(txns_a, txns_b)
    exceptions = generate_exceptions(txns_a, txns_b, ua, ub, matches)
    assert len(exceptions) >= 1


def test_exact_match_date_tolerance():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001")]
    txns_b = [make_txn("b1", "src_b", "2026-01-17", 1000.0, ref="INV-001")]
    matches, ua, ub = exact_match(txns_a, txns_b, date_tolerance_days=3)
    assert len(matches) == 1

    matches2, ua2, ub2 = exact_match(txns_a, txns_b, date_tolerance_days=1)
    assert len(matches2) == 0


# ---- COA mapping tests ----

def test_coa_suggest():
    from yoraito_recon.coa import suggest_mapping
    accts_a = ["Cash", "Accounts Receivable", "Revenue"]
    accts_b = ["Cash and Equivalents", "AR", "Sales Revenue"]
    suggestions = suggest_mapping(accts_a, accts_b)
    assert len(suggestions) >= 1
    # Cash should match
    cash_match = [s for s in suggestions if s["source_a"] == "Cash"]
    assert len(cash_match) == 1
    assert cash_match[0]["source_b"] == "Cash and Equivalents"


def test_coa_create_mapping():
    from yoraito_recon.coa import create_mapping
    m = create_mapping("Cash", "Cash and Equiv", "1000 - Cash")
    assert m.source_a_account == "Cash"
    assert m.unified_account == "1000 - Cash"
