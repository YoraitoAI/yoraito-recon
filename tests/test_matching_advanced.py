"""Tests for the engine's harder cases: many-to-many, sign handling, tolerance precision,
order independence, consistency in N-way groups and performance."""

import time

from yoraito_recon.matching import (
    combination_match_nway, exact_match_nway, fuzzy_match_nway, run_matching_nway,
    _vendor_similarity,
)
from yoraito_recon.models import MatchType, Transaction


def t(id, src, date, amount, ref="", vendor="", desc=""):
    return Transaction(id=id, source_id=src, date=date, amount=amount, reference=ref, vendor=vendor, description=desc)


# -- vendor names ---------------------------------------------------------

def test_vendor_similarity_tolerates_typos_and_noise_but_not_different_companies():
    assert _vendor_similarity("Globex Inc", "Globex Ine") >= 0.8
    assert _vendor_similarity("Initech", "Initec") >= 0.8
    assert _vendor_similarity("Soylent Corp", "Initrode Ltd") < 0.5
    assert _vendor_similarity("Inc", "Inc") == 1.0      # a name that is only a suffix still compares
    assert _vendor_similarity("", "") == 0.0


# -- tolerance precision --------------------------------------------------

def test_amount_tolerance_is_not_defeated_by_floating_point():
    # 100.11 - 100.10 is 0.010000000000005 in binary floating point
    a = [t("a", "A", "2026-01-01", 100.10, ref="X")]
    b = [t("b", "B", "2026-01-01", 100.11, ref="X")]
    groups, _ = exact_match_nway([a, b], amount_tolerance=0.01)
    assert len(groups) == 1
    groups, _ = fuzzy_match_nway([[t("a", "A", "2026-01-01", 100.10, vendor="V")],
                                  [t("b", "B", "2026-01-01", 100.11, vendor="V")]], amount_tolerance=0.01)
    assert len(groups) == 1


def test_zero_tolerance_requires_identical_amounts():
    a = [t("a", "A", "2026-01-01", 100.00, ref="X")]
    b = [t("b", "B", "2026-01-01", 100.01, ref="X")]
    groups, _ = exact_match_nway([a, b], amount_tolerance=0.0)
    assert groups == []


# -- sign handling --------------------------------------------------------

def test_signs_must_agree_by_default_but_can_be_ignored():
    gl = [t("g", "GL", "2026-01-01", -250.0, ref="PAY-1", vendor="Acme")]
    bank = [t("b", "BK", "2026-01-01", 250.0, ref="PAY-1", vendor="Acme")]
    groups, unmatched = run_matching_nway([gl, bank])
    assert groups == [] and len(unmatched["source_0"]) == 1
    groups, unmatched = run_matching_nway([gl, bank], ignore_sign=True)
    assert len(groups) == 1 and groups[0].match_type == MatchType.EXACT
    # the same through the fuzzy path (no reference)
    gl = [t("g", "GL", "2026-01-01", -250.0, vendor="Acme")]
    bank = [t("b", "BK", "2026-01-01", 250.0, vendor="Acme")]
    assert run_matching_nway([gl, bank])[0] == []
    assert run_matching_nway([gl, bank], ignore_sign=True)[0][0].match_type == MatchType.FUZZY


# -- fuzzy is order independent and consistent ----------------------------

def test_fuzzy_gives_each_item_its_best_partner_whatever_the_row_order():
    closer = t("a_close", "A", "2026-01-03", 100.0, vendor="Acme")
    farther = t("a_far", "A", "2026-01-05", 100.0, vendor="Acme")
    b = t("b1", "B", "2026-01-03", 100.0, vendor="Acme")
    for rows in ([farther, closer], [closer, farther]):
        groups, unmatched = fuzzy_match_nway([rows, [b]], date_tolerance_days=3)
        assert len(groups) == 1
        assert set(groups[0].transaction_ids) == {"a_close", "b1"}
        assert [x.id for x in unmatched["source_0"]] == ["a_far"]


def test_fuzzy_group_has_at_most_one_member_per_source_and_members_agree_pairwise():
    a = [t("a1", "A", "2026-01-01", 50.0, vendor="Acme")]
    b = [t("b1", "B", "2026-01-01", 50.0, vendor="Acme"), t("b2", "B", "2026-01-01", 50.0, vendor="Acme")]
    c = [t("c1", "C", "2026-01-01", 50.0, vendor="Acme"), t("c2", "C", "2026-01-01", 50.0, vendor="Other Co")]
    groups, unmatched = fuzzy_match_nway([a, b, c])
    for g in groups:
        assert len(set(g.source_ids)) == len(g.source_ids)
    three_way = [g for g in groups if len(g.members) == 3]
    assert len(three_way) == 1 and "c2" not in three_way[0].transaction_ids


# -- many-to-many ---------------------------------------------------------

def test_combination_matches_several_to_several():
    gl = [t("g1", "GL", "2026-02-02", 300.0, vendor="Acme Corp"), t("g2", "GL", "2026-02-02", 700.0, vendor="Acme Corp")]
    bank = [t("b1", "BK", "2026-02-03", 400.0, vendor="Acme Corp"), t("b2", "BK", "2026-02-03", 600.0, vendor="Acme Corp")]
    groups, unmatched = run_matching_nway([gl, bank])
    assert len(groups) == 1 and groups[0].match_type == MatchType.COMBINATION
    assert set(groups[0].transaction_ids) == {"g1", "g2", "b1", "b2"}
    assert not unmatched["source_0"] and not unmatched["source_1"]


def test_combination_needs_similar_vendor_and_close_dates():
    gl = [t("g1", "GL", "2026-02-02", 300.0, vendor="Acme"), t("g2", "GL", "2026-02-02", 700.0, vendor="Acme")]
    other_vendor = [t("b1", "BK", "2026-02-03", 400.0, vendor="Globex"), t("b2", "BK", "2026-02-03", 600.0, vendor="Globex")]
    assert combination_match_nway([gl, other_vendor])[0] == []
    too_late = [t("b1", "BK", "2026-03-03", 400.0, vendor="Acme"), t("b2", "BK", "2026-03-03", 600.0, vendor="Acme")]
    assert combination_match_nway([gl, too_late])[0] == []


def test_combination_does_not_pair_sums_that_differ():
    gl = [t("g1", "GL", "2026-02-02", 300.0, vendor="Acme"), t("g2", "GL", "2026-02-02", 700.0, vendor="Acme")]
    bank = [t("b1", "BK", "2026-02-03", 400.0, vendor="Acme"), t("b2", "BK", "2026-02-03", 650.0, vendor="Acme")]
    assert combination_match_nway([gl, bank])[0] == []


def test_one_to_many_is_still_partial_not_combination():
    gl = [t("g1", "GL", "2026-02-02", 1000.0, vendor="Acme")]
    bank = [t("b1", "BK", "2026-02-02", 400.0, vendor="Acme"), t("b2", "BK", "2026-02-02", 600.0, vendor="Acme")]
    groups, _ = run_matching_nway([gl, bank])
    assert [g.match_type for g in groups] == [MatchType.PARTIAL]


# -- robustness -----------------------------------------------------------

def test_bad_dates_and_empty_inputs_do_not_crash():
    a = [t("a", "A", "not-a-date", 10.0, vendor="X"), t("a2", "A", "", 20.0, ref="R")]
    b = [t("b", "B", "also bad", 10.0, vendor="X"), t("b2", "B", "", 20.0, ref="R")]
    groups, unmatched = run_matching_nway([a, b])
    assert groups == []  # without a usable date nothing can be confirmed
    assert run_matching_nway([[], []]) == ([], {"source_0": [], "source_1": []})


def test_large_inputs_finish_quickly():
    n = 3000
    gl = [t(f"g{i}", "GL", f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}", 100 + i * 1.37, vendor=f"Vendor {i % 60}") for i in range(n)]
    bank = [t(f"b{i}", "BK", f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}", 100 + i * 1.37, vendor=f"Vendor {i % 60}") for i in range(n)]
    started = time.time()
    groups, unmatched = run_matching_nway([gl, bank])
    elapsed = time.time() - started
    assert len(groups) == n and not unmatched["source_0"]
    assert elapsed < 20, f"matching {n}x{n} took {elapsed:.1f}s"
