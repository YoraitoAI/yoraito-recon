"""Tests for yoraito-recon AI module."""

import sys
from pathlib import Path

sys.path.insert(0, "src")

from yoraito_recon.ai import suggest_columns, suggest_matches, explain_exception, detect_anomalies, generate_rules


def test_suggest_columns_no_llm():
    result = suggest_columns(["Date", "Amount", "Ref", "Vendor"], [{"Date": "2026-01-01"}])
    assert result is None  # no LLM configured


def test_suggest_matches_no_llm():
    result = suggest_matches({"id": "t1", "amount": 100}, [{"id": "t2", "amount": 100}])
    assert result == []


def test_explain_exception_no_llm():
    result = explain_exception({}, {"reference": "INV-001"}, "GL")
    assert "INV-001" in result
    assert "GL" in result


def test_detect_anomalies_no_llm():
    result = detect_anomalies([{"id": "t1", "amount": 100}])
    assert result == []


def test_generate_rules_no_llm():
    result = generate_rules([{"a": {"amount": 100}, "b": {"amount": 100}}])
    assert result == []
