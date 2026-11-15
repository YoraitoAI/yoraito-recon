"""Tests for yoraito-recon AI module (LLM calls are faked)."""

import logging

import pytest

import yoraito_recon.ai as ai
from yoraito_recon.ai import (
    _extract_json, suggest_columns, suggest_matches, explain_exception, detect_anomalies, generate_rules,
)
from yoraito_recon.llm import get_llm_call


def fake_llm(reply):
    return lambda system, prompt: reply


# -- AI off (the default) ------------------------------------------------------

def test_ai_is_off_without_configuration():
    assert get_llm_call() is None


def test_suggest_columns_no_llm():
    assert suggest_columns(["Date", "Amount", "Ref", "Vendor"], [{"Date": "2026-01-01"}]) is None


def test_suggest_matches_no_llm():
    assert suggest_matches({"id": "t1", "amount": 100}, [{"id": "t2", "amount": 100}]) == []


def test_explain_exception_no_llm():
    result = explain_exception({}, {"reference": "INV-001"}, "GL")
    assert "INV-001" in result and "GL" in result


def test_detect_anomalies_no_llm():
    assert detect_anomalies([{"id": "t1", "amount": 100}]) == []


def test_generate_rules_no_llm():
    assert generate_rules([{"match_type": "exact", "transactions": []}]) == []


def test_llm_not_enabled_by_stray_openai_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-never-be-used")
    assert get_llm_call() is None


# -- JSON extraction ------------------------------------------------------------

def test_extract_json_handles_fences_prose_and_nesting():
    assert _extract_json('```json\n{"a": {"b": 1}}\n```', dict) == {"a": {"b": 1}}
    assert _extract_json('Sure! Here you go: [1, 2, {"x": [3]}] hope that helps', list) == [1, 2, {"x": [3]}]
    assert _extract_json("no json here", list) is None
    assert _extract_json("[1,2]", dict) is None


# -- AI on (faked) ----------------------------------------------------------------

def test_suggest_columns_with_nested_json_reply_and_filtering(monkeypatch):
    monkeypatch.setattr(ai, "get_llm_call",
                        lambda: fake_llm('Here: {"date": "Posted", "amount": "Money", "vendor": "Not A Header"}'))
    out = suggest_columns(["Posted", "Money"], [])
    assert out == {"date": "Posted", "amount": "Money"}     # hallucinated header dropped


def test_suggest_matches_and_rules_and_anomalies(monkeypatch):
    monkeypatch.setattr(ai, "get_llm_call", lambda: fake_llm('[{"transaction_id": "t2", "likelihood": "high", "reason": "x"}]'))
    assert suggest_matches({}, [])[0]["transaction_id"] == "t2"
    monkeypatch.setattr(ai, "get_llm_call", lambda: fake_llm('["duplicate 100.00 on 2026-01-01", {"odd": 1}]'))
    out = detect_anomalies([{"id": "t"}])
    assert out[0].startswith("duplicate") and isinstance(out[1], str)
    monkeypatch.setattr(ai, "get_llm_call", lambda: fake_llm('[{"name": "r1"}]'))
    assert generate_rules([{}]) == [{"name": "r1"}]


def test_failures_are_logged_not_silent(monkeypatch, caplog):
    def boom(system, prompt):
        raise ImportError("openai package required")
    monkeypatch.setattr(ai, "get_llm_call", lambda: boom)
    with caplog.at_level(logging.WARNING, logger="yoraito_recon.ai"):
        assert suggest_matches({}, []) == []
        assert "Could not generate explanation" in explain_exception({}, {}, "GL")
    assert "openai package required" in caplog.text
