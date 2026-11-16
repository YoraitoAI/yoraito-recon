"""Tests for chart-of-accounts mapping suggestions."""

from yoraito_recon.coa import suggest_mapping


def test_same_code_different_wording():
    (s,) = suggest_mapping(["1000 - Cash"], ["1000 Cash at bank"])
    assert s["confidence"] == 0.95 and s["reason"] == "same account code"


def test_same_name_without_codes():
    (s,) = suggest_mapping(["Accounts Payable"], ["accounts payable"])
    assert s["confidence"] == 1.0 and s["reason"] == "same name"


def test_similar_names_and_threshold():
    out = suggest_mapping(["Office Supplies Expense"], ["Office Supplies", "Rent"])
    assert [(s["source_a"], s["source_b"]) for s in out] == [("Office Supplies Expense", "Office Supplies")]
    assert suggest_mapping(["Cash"], ["Payroll Liabilities"]) == []


def test_one_to_one_assignment():
    out = suggest_mapping(["Cash", "Cash Equivalents"], ["Cash"])
    assert len(out) == 1 and out[0]["source_a"] == "Cash"   # the exact name wins; B is not reused


def test_sorted_by_confidence_and_blank_lines_ignored():
    out = suggest_mapping(["", "Sales Revenue", "Cash"], ["Cash", "Revenue - Sales", ""])
    assert out[0]["source_a"] == "Cash" and out[0]["confidence"] == 1.0
    assert [s["confidence"] for s in out] == sorted((s["confidence"] for s in out), reverse=True)
