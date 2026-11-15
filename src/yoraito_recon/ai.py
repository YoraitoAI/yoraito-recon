"""AI integration for yoraito-recon.

AI proposes, code executes. AI never calculates matches or confidence scores.
AI is used for:
1. Column mapping suggestions (when auto-detection fails)
2. Match suggestions for exceptions
3. Exception explanations (why something didn't match)
4. Anomaly detection (duplicates, unusual patterns)
5. Rule generation from observed patterns

Every function degrades gracefully when no LLM is configured (see ``llm.get_llm_call``).
When an LLM *is* configured but the call fails, the failure is logged (logger
``yoraito_recon.ai``) rather than silently discarded.
"""

from __future__ import annotations

import json
import logging
import re

from yoraito_recon.llm import get_llm_call

log = logging.getLogger(__name__)


def _extract_json(text: str, expect: type) -> list | dict | None:
    """Find the first JSON value of type ``expect`` (list or dict) in an LLM reply.

    Handles ```json fences and surrounding prose, and nested structures.
    """
    text = re.sub(r"```(?:json)?", "", text or "", flags=re.IGNORECASE).strip()
    decoder = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch in "[{":
            try:
                obj, _ = decoder.raw_decode(text[i:])
            except ValueError:
                continue
            if isinstance(obj, expect):
                return obj
    return None


def _ask(llm, system: str, prompt: str, expect: type):
    """Call the LLM and parse a JSON reply; returns None on any failure (logged)."""
    try:
        return _extract_json(llm(system, prompt), expect)
    except Exception as e:  # network, auth, missing SDK, bad JSON ...
        log.warning("AI call failed: %s", e)
        return None


def suggest_columns(headers: list[str], sample_rows: list[dict]) -> dict[str, str] | None:
    """AI suggests column mapping when auto-detection fails.

    Returns dict mapping field_name -> header_name, or None if AI unavailable.
    """
    llm = get_llm_call()
    if llm is None:
        return None

    prompt = f"""Given these column headers from a financial data file: {headers}

And these sample rows: {json.dumps(sample_rows[:3], default=str)}

Map each column to one of these fields: date, amount, reference, vendor, description, account_code, account_name, currency.

Return a JSON object mapping field_name -> header_name. Only include fields you can confidently map.
If a column doesn't match any field, skip it."""

    result = _ask(llm, "You are a financial data expert. Return only valid JSON.", prompt, dict)
    if not isinstance(result, dict):
        return None
    # only accept mappings that point at real headers
    return {k: v for k, v in result.items() if isinstance(v, str) and v in headers} or None


def suggest_matches(exception_txn: dict, candidate_txns: list[dict]) -> list[dict]:
    """AI suggests likely matches for an exception.

    Returns list of {transaction_id, likelihood, reason} dicts.
    """
    llm = get_llm_call()
    if llm is None:
        return []

    prompt = f"""Given this unmatched transaction:
{json.dumps(exception_txn, default=str)}

And these candidate transactions from other sources:
{json.dumps(candidate_txns[:10], default=str)}

Suggest which candidates might match, with a reason for each. Return a JSON array of objects:
[{{"transaction_id": "...", "likelihood": "high/medium/low", "reason": "..."}}]"""

    return _ask(llm, "You are a reconciliation expert. Return only valid JSON.", prompt, list) or []


def explain_exception(exception: dict, transaction: dict, source_name: str) -> str:
    """AI explains why a transaction didn't match.

    Returns a plain-English explanation.
    """
    llm = get_llm_call()
    if llm is None:
        return (f"Transaction {transaction.get('reference') or transaction.get('id', '')} in {source_name} "
                f"was not matched. No AI available for explanation.")

    prompt = f"""This transaction from {source_name} was not matched during reconciliation:
{json.dumps(transaction, default=str)}

Exception type: {exception.get('type', 'unknown')}
Reason: {exception.get('reason', 'unknown')}

Explain in 2-3 sentences why this transaction likely didn't match and what the user should check. Be specific about amounts, dates, and references."""

    try:
        return llm("You are a reconciliation expert. Be concise and specific.", prompt)
    except Exception as e:
        log.warning("AI explanation failed: %s", e)
        return f"Could not generate explanation: {e}"


def detect_anomalies(transactions: list[dict]) -> list[str]:
    """AI detects unusual patterns in transactions.

    Returns list of anomaly descriptions.
    """
    llm = get_llm_call()
    if llm is None:
        return []

    sample = transactions[:50]  # keep the prompt within token limits
    prompt = f"""Analyze these {len(transactions)} transactions for anomalies:
{json.dumps(sample, default=str)}

Look for:
1. Duplicate transactions (same amount, date, vendor)
2. Unusual amounts (outliers)
3. Missing references
4. Date gaps or clustering
5. Round-number patterns

Return a JSON array of anomaly descriptions (strings). If no anomalies, return []."""

    result = _ask(llm, "You are a financial auditor. Return only valid JSON array.", prompt, list) or []
    return [a if isinstance(a, str) else json.dumps(a) for a in result]


def generate_rules(matched_groups: list[dict]) -> list[dict]:
    """AI proposes matching rules from observed patterns.

    ``matched_groups`` is a list of ``{match_type, confidence, transactions: [...]}`` dicts.
    Returns list of {name, description, criteria} rule dicts.
    """
    llm = get_llm_call()
    if llm is None:
        return []

    prompt = f"""Based on these successfully matched groups of transactions:
{json.dumps(matched_groups[:20], default=str)}

Propose 2-3 matching rules that could automate future reconciliations. Each rule should have:
- name: short rule name
- description: what it does
- criteria: {{amount_tolerance, date_tolerance_days, vendor_match, reference_match}}

Return a JSON array of rule objects."""

    return _ask(llm, "You are a reconciliation expert. Return only valid JSON.", prompt, list) or []
