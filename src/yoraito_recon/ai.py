"""AI integration for yoraito-recon.

AI proposes, code executes. AI never calculates matches or confidence scores.
AI is used for:
1. Column mapping suggestions (when auto-detection fails)
2. Match suggestions for exceptions
3. Exception explanations (why something didn't match)
4. Anomaly detection (duplicates, unusual patterns)
5. Rule generation from observed patterns
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from yoraito_recon.llm import get_llm_call  # reuse from model-diff pattern

# We'll create a local llm module
try:
    from yoraito_recon.llm import get_llm_call
except ImportError:
    def get_llm_call():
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

    try:
        result = llm("You are a financial data expert. Return only valid JSON.", prompt)
        # Parse JSON from response
        import re
        json_match = re.search(r'\{[^}]+\}', result)
        if json_match:
            return json.loads(json_match.group())
    except Exception:
        pass
    return None


def suggest_matches(exception_txn: dict, candidate_txns: list[dict]) -> list[dict]:
    """AI suggests likely matches for an exception.

    Returns list of {transaction_id, confidence, reason} dicts.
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

    try:
        result = llm("You are a reconciliation expert. Return only valid JSON.", prompt)
        import re
        json_match = re.search(r'\[.*\]', result, re.DOTALL)
        if json_match:
            return json.loads(json_match.group())
    except Exception:
        pass
    return []


def explain_exception(exception: dict, transaction: dict, source_name: str) -> str:
    """AI explains why a transaction didn't match.

    Returns a plain-English explanation.
    """
    llm = get_llm_call()
    if llm is None:
        return f"Transaction {transaction.get('reference', transaction.get('id', ''))} in {source_name} was not matched. No AI available for explanation."

    prompt = f"""This transaction from {source_name} was not matched during reconciliation:
{json.dumps(transaction, default=str)}

Exception type: {exception.get('type', 'unknown')}
Reason: {exception.get('reason', 'unknown')}

Explain in 2-3 sentences why this transaction likely didn't match and what the user should check. Be specific about amounts, dates, and references."""

    try:
        return llm("You are a reconciliation expert. Be concise and specific.", prompt)
    except Exception as e:
        return f"Could not generate explanation: {e}"


def detect_anomalies(transactions: list[dict]) -> list[str]:
    """AI detects unusual patterns in transactions.

    Returns list of anomaly descriptions.
    """
    llm = get_llm_call()
    if llm is None:
        return []

    # Sample transactions to avoid token limits
    sample = transactions[:50]
    prompt = f"""Analyze these {len(transactions)} transactions for anomalies:
{json.dumps(sample, default=str)}

Look for:
1. Duplicate transactions (same amount, date, vendor)
2. Unusual amounts (outliers)
3. Missing references
4. Date gaps or clustering
5. Round-number patterns

Return a JSON array of anomaly descriptions (strings). If no anomalies, return []."""

    try:
        result = llm("You are a financial auditor. Return only valid JSON array.", prompt)
        import re
        json_match = re.search(r'\[.*\]', result, re.DOTALL)
        if json_match:
            return json.loads(json_match.group())
    except Exception:
        pass
    return []


def generate_rules(matched_pairs: list[dict]) -> list[dict]:
    """AI proposes matching rules from observed patterns.

    Returns list of {name, description, criteria} rule dicts.
    """
    llm = get_llm_call()
    if llm is None:
        return []

    prompt = f"""Based on these successfully matched transaction pairs:
{json.dumps(matched_pairs[:20], default=str)}

Propose 2-3 matching rules that could automate future reconciliations. Each rule should have:
- name: short rule name
- description: what it does
- criteria: {{amount_tolerance, date_tolerance_days, vendor_match, reference_match}}

Return a JSON array of rule objects."""

    try:
        result = llm("You are a reconciliation expert. Return only valid JSON.", prompt)
        import re
        json_match = re.search(r'\[.*\]', result, re.DOTALL)
        if json_match:
            return json.loads(json_match.group())
    except Exception:
        pass
    return []
