"""Clarification requests: turn the open items into questions someone can send.

Every item still open after matching is a question for whoever owns that file ("is this a timing difference?",
"was this entered twice?"). This builds those questions from the evidence in the results - never from guesswork - with a
priority, groups them by the file they came from and drafts a ready-to-send message per group.

The text is deterministic. ``polish=True`` may ask the configured AI provider to tidy the wording of a message; if no
provider is configured, or the call fails, the deterministic text is returned unchanged. The AI never changes a number:
a polished message is rejected unless it still contains every amount of the original.
"""

from __future__ import annotations

import re

from .reliability import materiality, open_items, parse_date, reference_date

PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def _money(v) -> str:
    return "?" if v is None else f"{float(v):,.2f}"


def _describe(t: dict) -> str:
    bits = [t.get("date"), _money(t.get("amount")), t.get("reference"), t.get("vendor")]
    return " ".join(str(b) for b in bits if b)


def _question(e: dict, others: list[str]) -> str:
    t, kind = e["transaction"], e["type"]
    where = " or ".join(f"'{o}'" for o in others) or "the other files"
    near = e["suggested"][0] if e.get("suggested") else None
    head = f"{_describe(t)} is in '{t.get('source_name')}'"
    if kind == "amount_mismatch" and near:
        diff = abs(float(t.get("amount") or 0) - float(near.get("amount") or 0))
        return (f"{head}, but the closest item in '{near.get('source_name')}' ({_describe(near)}) differs by "
                f"{diff:,.2f}. Which amount is right, or is the difference a fee, tax or part payment?")
    if kind == "date_mismatch" and near:
        return (f"{head}, but the closest item in '{near.get('source_name')}' ({_describe(near)}) is dated differently. "
                "Is this a timing difference, and when was it actually settled?")
    if kind == "vendor_mismatch" and near:
        return (f"{head}, and the amount matches '{near.get('source_name')}' ({_describe(near)}) but the names differ. "
                "Is it the same party under another name?")
    return (f"{head} and has no counterpart in {where}. Was it recorded elsewhere, is it a timing item, "
            "or is an entry missing or entered twice?")


def _priority(e: dict, limit: float, ref) -> tuple[str, int | None]:
    t = e["transaction"]
    amount = abs(float(t.get("amount") or 0))
    d = parse_date(t.get("date"))
    age = max(0, (ref - d).days) if d else None
    if (limit and amount >= limit) or (age is not None and age > 60):
        return "high", age
    if (limit and amount >= limit / 5) or (age is not None and age > 30):
        return "medium", age
    return "low", age


def _message(owner: str, items: list[dict]) -> tuple[str, str]:
    total = sum(abs(i["amount"]) for i in items)
    subject = f"Reconciliation query: {len(items)} item(s) in '{owner}' need your input (total {total:,.2f})"
    lines = ["Hello,", "",
             f"While reconciling '{owner}' against the other files we could not match the items below. "
             "Could you tell us what each one is?", ""]
    for n, i in enumerate(items, 1):
        lines.append(f"{n}. [{i['priority'].upper()}] {i['question']}")
    lines += ["", "A short reply per item is enough (for example: 'timing, clears next week' or 'entered twice, please "
              "delete'). Thank you."]
    return subject, "\n".join(lines)


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d[\d,]*\.\d{2}", text))


def _polish(body: str) -> tuple[str, bool]:
    """Ask the configured AI to tidy the wording. Returns (text, used). Falls back to the original on any problem."""
    from .llm import get_llm_call
    llm = get_llm_call()
    if llm is None:
        return body, False
    try:
        out = llm("You rewrite short business emails. Keep every number, date, reference and name exactly as written. "
                  "Do not add facts. Reply with the email text only.", body)
    except Exception:
        return body, False
    out = (out or "").strip()
    if not out or not _numbers(body) <= _numbers(out):
        return body, False
    return out, True


def build_queries(results: dict, polish: bool = False) -> dict:
    """Open items -> questions, grouped by the file they came from, most urgent first."""
    s = results.get("summary") or {}
    if not s.get("has_run"):
        return {"has_run": False, "total_open": 0, "groups": [], "ai_used": False}
    ref, limit = reference_date(results), materiality(results)
    names = [x["name"] for x in results.get("sources") or []]
    by_owner: dict[str, list[dict]] = {}
    for e in open_items(results):
        t = e["transaction"]
        pr, age = _priority(e, limit, ref)
        owner = t.get("source_name") or "Unknown file"
        by_owner.setdefault(owner, []).append({
            "exception_id": e["id"], "priority": pr, "age_days": age, "amount": float(t.get("amount") or 0),
            "date": t.get("date"), "reference": t.get("reference"), "vendor": t.get("vendor"), "type": e["type"],
            "question": _question(e, [n for n in names if n != owner]),
        })
    groups, ai_used = [], False
    for owner, items in by_owner.items():
        items.sort(key=lambda i: (PRIORITY_ORDER[i["priority"]], -abs(i["amount"])))
        subject, body = _message(owner, items)
        if polish:
            body, used = _polish(body)
            ai_used = ai_used or used
        counts = {p: sum(1 for i in items if i["priority"] == p) for p in PRIORITY_ORDER}
        groups.append({"owner": owner, "count": len(items), "total_amount": round(sum(abs(i["amount"]) for i in items), 2),
                       "priorities": counts, "subject": subject, "body": body, "items": items})
    groups.sort(key=lambda g: (-g["priorities"]["high"], -g["total_amount"]))
    return {"has_run": True, "total_open": sum(g["count"] for g in groups), "groups": groups, "ai_used": ai_used}
