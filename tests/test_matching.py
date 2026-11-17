"""Tests for yoraito-recon matching engine."""

from yoraito_recon.models import Transaction, ExceptionType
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
    # legal suffixes and punctuation are ignored
    assert _vendor_similarity("Acme", "Acme Corp") == 1.0
    assert _vendor_similarity("ACME Corporation", "Acme Corp.") == 1.0
    # one name containing the other is a strong but not perfect match
    assert _vendor_similarity("Acme", "Acme Global") == 0.8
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


def test_exact_match_third_source_disagreeing_does_not_block_the_other_two():
    """Regression: a 3-way run used to require *every* source with the reference to agree."""
    a = [make_txn("a1", "A", "2026-01-15", 1000.0, ref="INV-001")]
    b = [make_txn("b1", "B", "2026-01-15", 1000.0, ref="INV-001")]
    c = [make_txn("c1", "C", "2026-01-15", 999.0, ref="INV-001")]  # different amount
    groups, unmatched = exact_match_nway([a, b, c])
    assert len(groups) == 1
    assert sorted(groups[0].transaction_ids) == ["a1", "b1"]
    assert [t.id for t in unmatched["source_2"]] == ["c1"]


def test_exact_match_anchor_need_not_be_first_source():
    a = [make_txn("a1", "A", "2026-01-15", 1.0, ref="INV-9")]            # same ref, different amount
    b = [make_txn("b1", "B", "2026-01-15", 500.0, ref="INV-001")]
    c = [make_txn("c1", "C", "2026-01-15", 500.0, ref="INV-001")]
    groups, _ = exact_match_nway([a, b, c])
    assert len(groups) == 1 and sorted(groups[0].transaction_ids) == ["b1", "c1"]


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


def test_fuzzy_confidence_is_averaged_over_sources_not_left_over_from_last_loop():
    """Regression: confidence used the *last* other-source's best score, which could be 0."""
    a = [make_txn("a1", "A", "2026-01-15", 100.0, vendor="Acme")]
    b = [make_txn("b1", "B", "2026-01-15", 100.0, vendor="Acme")]
    c = [make_txn("c1", "C", "2026-01-15", 55.0, vendor="Nobody")]  # no candidate in the last source
    groups, _ = fuzzy_match_nway([a, b, c])
    assert len(groups) == 1
    assert groups[0].confidence > 0.9


def test_partial_payment_nway():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [
        make_txn("b1", "src_b", "2026-01-15", 400.0, vendor="Acme"),
        make_txn("b2", "src_b", "2026-01-16", 600.0, vendor="Acme"),
    ]
    groups, unmatched = partial_match_nway([txns_a, txns_b])
    assert len(groups) >= 1
    assert groups[0].match_type.value == "partial"


def test_partial_finds_subset_even_when_a_greedy_pick_would_fail():
    """Greedy-in-order picks 700 first and dead-ends; subset search finds 400 + 600."""
    a = [make_txn("a1", "A", "2026-01-15", 1000.0)]
    b = [make_txn("b1", "B", "2026-01-15", 700.0),
         make_txn("b2", "B", "2026-01-15", 400.0),
         make_txn("b3", "B", "2026-01-15", 600.0)]
    groups, unmatched = partial_match_nway([a, b])
    assert len(groups) == 1
    assert sorted(groups[0].transaction_ids) == ["a1", "b2", "b3"]
    assert [t.id for t in unmatched["source_1"]] == ["b1"]


def test_partial_many_payments_to_one_invoice_in_other_direction():
    a = [make_txn("a1", "A", "2026-01-15", 100.0), make_txn("a2", "A", "2026-01-15", 50.0)]
    b = [make_txn("b1", "B", "2026-01-15", 150.0)]
    groups, _ = partial_match_nway([a, b])
    assert len(groups) == 1 and sorted(groups[0].transaction_ids) == ["a1", "a2", "b1"]


def test_partial_does_not_mix_signs():
    a = [make_txn("a1", "A", "2026-01-15", 100.0)]
    b = [make_txn("b1", "B", "2026-01-15", 150.0), make_txn("b2", "B", "2026-01-15", -50.0)]
    groups, _ = partial_match_nway([a, b])
    assert groups == []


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


def test_run_matching_never_uses_a_transaction_twice():
    a = [make_txn(f"a{i}", "A", "2026-01-15", 100.0, ref="INV-1", vendor="Acme") for i in range(3)]
    b = [make_txn(f"b{i}", "B", "2026-01-15", 100.0, ref="INV-1", vendor="Acme") for i in range(2)]
    groups, unmatched = run_matching_nway([a, b])
    used = [tid for g in groups for tid in g.transaction_ids]
    assert len(used) == len(set(used))
    assert len(unmatched["source_0"]) == 1


def test_run_matching_is_deterministic():
    def build():
        a = [make_txn(f"a{i}", "A", "2026-01-15", 10.0 * i, ref=f"R{i}") for i in range(1, 8)]
        b = [make_txn(f"b{i}", "B", "2026-01-15", 10.0 * i, ref=f"R{i}") for i in range(1, 8)]
        return [a, b]
    first = [tuple(g.transaction_ids) for g in run_matching_nway(build())[0]]
    second = [tuple(g.transaction_ids) for g in run_matching_nway(build())[0]]
    assert first == second


def test_three_way_matching():
    """Test N-way with 3 sources."""
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    txns_c = [make_txn("c1", "src_c", "2026-01-15", 1000.0, ref="INV-001", vendor="Acme")]
    groups, unmatched = run_matching_nway([txns_a, txns_b, txns_c])
    assert len(groups) >= 1
    g = groups[0]
    assert len(g.members) == 3
    assert g.is_full_match(3) is True
    assert g.is_full_match(4) is False


def test_generate_exceptions_nway():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, vendor="Acme")]
    txns_b = [make_txn("b1", "src_b", "2026-01-20", 500.0, vendor="Beta")]
    groups, unmatched = run_matching_nway([txns_a, txns_b])
    exceptions = generate_exceptions_nway([txns_a, txns_b], unmatched, groups)
    assert len(exceptions) == 2
    assert all(e.type == ExceptionType.UNMATCHED for e in exceptions)


def test_exception_ids_are_stable_across_runs():
    a = [make_txn("a1", "A", "2026-01-15", 1000.0)]
    b = [make_txn("b1", "B", "2026-01-15", 5.0)]
    ids = []
    for _ in range(2):
        groups, unmatched = run_matching_nway([a, b])
        ids.append([e.id for e in generate_exceptions_nway([a, b], unmatched, groups)])
    assert ids[0] == ids[1] == ["exc_a1", "exc_b1"]


def test_exception_type_date_mismatch():
    a = [make_txn("a1", "A", "2026-01-01", 780.0, vendor="Hooli")]
    b = [make_txn("b1", "B", "2026-01-25", 780.0, vendor="Hooli")]
    groups, unmatched = run_matching_nway([a, b])
    exc = generate_exceptions_nway([a, b], unmatched, groups)
    assert {e.type for e in exc} == {ExceptionType.DATE_MISMATCH}
    assert exc[0].suggested_matches == ["b1"]
    assert "24 days" in exc[0].reason


def test_exception_type_amount_mismatch():
    a = [make_txn("a1", "A", "2026-01-01", 515.75, vendor="Pied Piper")]
    b = [make_txn("b1", "B", "2026-01-02", 515.00, vendor="Pied Piper")]
    groups, unmatched = run_matching_nway([a, b])
    exc = generate_exceptions_nway([a, b], unmatched, groups)
    assert {e.type for e in exc} == {ExceptionType.AMOUNT_MISMATCH}


def test_exception_type_vendor_mismatch():
    a = [make_txn("a1", "A", "2026-01-01", 100.0, vendor="Acme")]
    b = [make_txn("b1", "B", "2026-01-01", 100.0, vendor="Totally Different Name")]
    groups, unmatched = run_matching_nway([a, b])
    exc = generate_exceptions_nway([a, b], unmatched, groups)
    assert {e.type for e in exc} == {ExceptionType.VENDOR_MISMATCH}


def test_exact_match_date_tolerance():
    txns_a = [make_txn("a1", "src_a", "2026-01-15", 1000.0, ref="INV-001")]
    txns_b = [make_txn("b1", "src_b", "2026-01-17", 1000.0, ref="INV-001")]
    groups, unmatched = exact_match_nway([txns_a, txns_b], date_tolerance_days=3)
    assert len(groups) == 1

    groups2, unmatched2 = exact_match_nway([txns_a, txns_b], date_tolerance_days=1)
    assert len(groups2) == 0
