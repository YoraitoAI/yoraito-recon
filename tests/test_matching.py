"""Tests for yoraito-recon matching engine."""

import sys
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.models import Transaction
from yoraito_recon.matching import (
    exact_match_nway, fuzzy_match_nway, partial_match_nway, run_matching_nway,
    generate_exceptions_nway,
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


def test_exact_match_nway():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    groups, unmatched = exact_match_nway([txns_a, txns_b])
    assert len(groups) == 1
    assert groups[0].match_type.value == "exact"
    assert groups[0].confidence == 1.0
    assert len(unmatched["source_0"]) == 0
    assert len(unmatched["source_1"]) == 0


def test_exact_match_no_reference():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 1000.0, vendor="Acme")]
    groups, unmatched = exact_match_nway([txns_a, txns_b])
    assert len(groups) == 0
    assert len(unmatched["source_0"]) == 1
    assert len(unmatched["source_1"]) == 1


def test_fuzzy_match_nway():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme Corp")]
    txns_b = [make_txn("b1", "src_b", "2026-01-16", 1000.0, vendor="Acme Corporation")]
    groups, unmatched = fuzzy_match_nway([txns_a, txns_b])
    assert len(groups) >= 1
    assert groups[0].match_type.value == "fuzzy"


def test_fuzzy_no_match_different_amount():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 2000.0, vendor="Acme")]
    groups, unmatched = fuzzy_match_nway([txns_a, txns_b])
    assert len(groups) == 0


def test_partial_payment_nway():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [
        make_txn("b1", "src_b", "2026-01-15", 400.0, vendor="Acme"),
        make_txn("b2", "src_b", "2026-01-16", 600.0, vendor="Acme"),
    ]
    groups, unmatched = partial_match_nway([txns_a, txns_b])
    assert len(groups) >= 1
    assert groups[0].match_type.value == "partial"


def test_run_matching_nway():
    txns_a = [
        make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme"),
        make_txn("a2", "src_a", "2026-01-20", 500.0, vendor="Beta Inc"),
    ]
    txns_b = [
        make_txn("b1", "src_b", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme"),
        make_txn("b2", "src_b", "2026-01-21", 500.0, vendor="Beta Inc"),
        make_txn("b3", "src_b", "2026-01-22", 250.0, vendor="Gamma"),
    ]
    groups, unmatched = run_matching_nway([txns_a, txns_b])
    assert len(groups) >= 2
    assert len(unmatched["source_1"]) == 1  # Gamma unmatched


def test_three_way_matching():
    """Test N-way with 3 sources."""
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    txns_c = [make_txn("c1", "src_c", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    groups, unmatched = run_matching_nway([txns_a, txns_b, txns_c])
    assert len(groups) >= 1
    # Full match should span all 3 sources
    g = groups[0]
    assert len(g.members) == 3


def test_generate_exceptions_nway():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-20", 500.0, vendor="Beta")]
    groups, unmatched = run_matching_nway([txns_a, txns_b])
    exceptions = generate_exceptions_nway([txns_a, txns_b], unmatched, groups)
    assert len(exceptions) >= 1


def test_exact_match_date_tolerance():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001")]
    txns_b = [make_txn("b1", "src_b", "2026-01-17", 1000.0, ref="INV-001")]
    groups, unmatched = exact_match_nway([txns_a, txns_b], date_tolerance_days=3)
    assert len(groups) == 1

    groups2, unmatched2 = exact_match_nway([txns_a, txns_b], date_tolerance_days=1)
    assert len(groups2) == 0
