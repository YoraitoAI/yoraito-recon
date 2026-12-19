"""Read-only tools the chat assistant can call to look things up in the user's reconciliation (the "retrieval over your data" part).

The model never sees the whole database. It sees a short snapshot (``chat.build_context``) and, when a question needs specifics ("which
items are open for Acme?", "what matched INV-1001?"), it calls one of these tools. Each tool reads through the same functions that drive the
dashboard, returns a small JSON object, and cannot change anything: there is no write path in this module.

These are in-process functions, not the MCP protocol. ``mcp_server.py`` exposes similar functions to *outside* agents (Claude Desktop etc.);
the in-app chat calls the shared core directly, which needs no extra process or port.
"""

from __future__ import annotations

import json
import re
from typing import Any

from . import knowledge
from .reliability import run_battery
from .storage import ReconStore

MAX_RESULT_CHARS = 6000          # a tool result is trimmed to this size before the model sees it
MAX_ITEMS = 25

TOOL_LABELS = {
    "list_open_items": "Open items", "search_transactions": "Transactions", "get_match_groups": "Matches",
    "get_checks": "Reliability checks", "list_saved_runs": "Saved runs", "search_help": "Help",
}

_KINDS = ["unmatched", "amount_mismatch", "date_mismatch", "vendor_mismatch"]


def _fn(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": properties, "required": required or []}}}


TOOLS = [
    _fn("list_open_items",
        "List items that still need review (no counterpart, amount differs, date too far apart, name differs). "
        "Use for 'what is open', 'largest open items', 'open items in the bank file'.",
        {"file": {"type": "string", "description": "Only this file/source name (partial match ok)"},
         "kind": {"type": "string", "enum": _KINDS},
         "status": {"type": "string", "enum": ["open", "resolved", "dismissed", "all"], "description": "default open"},
         "min_amount": {"type": "number", "description": "Only items whose absolute amount is at least this"},
         "sort": {"type": "string", "enum": ["amount", "date"], "description": "default amount (largest first)"},
         "limit": {"type": "integer", "description": f"max {MAX_ITEMS}"}}),
    _fn("search_transactions",
        "Find transactions by reference, vendor/name, description or amount text, and say whether each is matched or open. "
        "Use for 'what happened to INV-1001', 'anything from Acme', 'the 4,800 payment'.",
        {"query": {"type": "string"}, "file": {"type": "string", "description": "Only this file/source name"},
         "limit": {"type": "integer", "description": f"max {MAX_ITEMS}"}}, ["query"]),
    _fn("get_match_groups",
        "List matched groups (which items were paired, how, and how confident). Optionally filter by match type or by text in any member.",
        {"type": {"type": "string", "enum": ["exact", "fuzzy", "probabilistic", "partial", "combination"]},
         "query": {"type": "string", "description": "Text to look for in a member's reference, name or amount"},
         "limit": {"type": "integer", "description": "max 15"}}),
    _fn("get_checks", "The reliability checks on the current result (pass/warn/fail with evidence) and whether the sign-off gate is open.", {}),
    _fn("list_saved_runs", "Saved reconciliations in History with their reconciled rate, open count and sign-off status.",
        {"limit": {"type": "integer", "description": "max 10"}}),
    _fn("search_help", "Look up how Yoraito Recon works (features, settings, terms, workflow) in the project's help text.",
        {"query": {"type": "string"}}, ["query"]),
]


# -- helpers -----------------------------------------------------------------------------------------

def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _clip(n: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(n)))
    except (TypeError, ValueError):
        return default


def _same_file(name: str | None, wanted: str | None) -> bool:
    return not wanted or wanted.strip().lower() in (name or "").lower()


def _amount_forms(amount: Any) -> set[str]:
    a = _num(amount)
    if a is None:
        return set()
    return {f"{abs(a):.2f}", f"{abs(a):,.2f}", f"{abs(a):.0f}", f"{abs(a):,.0f}"}


def _item(e: dict) -> dict:
    t = e["transaction"]
    return {"id": e["id"], "file": t.get("source_name"), "date": t.get("date"), "amount": t.get("amount"),
            "reference": t.get("reference"), "name": t.get("vendor") or t.get("description"), "kind": e["type"],
            "status": e["status"], "why": e.get("reason"), "resolution": e.get("resolution")}


def _member(m: dict) -> dict:
    return {"file": m.get("source_name"), "date": m.get("date"), "amount": m.get("amount"),
            "reference": m.get("reference"), "name": m.get("vendor") or m.get("description")}


def _fit(payload: dict, list_key: str) -> dict:
    """Trim ``payload[list_key]`` until the JSON fits the size cap, and say so."""
    rows = payload[list_key]
    while rows and len(json.dumps(payload, default=str)) > MAX_RESULT_CHARS:
        rows.pop()
        payload["shown"] = len(rows)
        payload["note"] = "Result trimmed to fit; ask for a narrower filter to see more."
    return payload


# -- the toolbox ------------------------------------------------------------------------------------

class Toolbox:
    """Runs the tools for one chat request. The results are built once and reused by every tool call in that request."""

    def __init__(self, store: ReconStore):
        self.store = store
        self._results: dict | None = None

    @property
    def results(self) -> dict:
        if self._results is None:
            from .workflow import get_results
            self._results = get_results(self.store)
        return self._results

    def run(self, name: str, args: dict | None) -> dict:
        """Execute a tool. Never raises: a bad call comes back as ``{"error": ...}`` so the model can correct itself."""
        fn = getattr(self, "_t_" + str(name), None) if name in TOOL_LABELS else None
        if fn is None:
            return {"error": f"Unknown tool {name!r}. Available: {', '.join(TOOL_LABELS)}."}
        try:
            return fn(**(args if isinstance(args, dict) else {}))
        except TypeError as e:
            return {"error": f"Bad arguments for {name}: {e}"}
        except Exception as e:  # a tool must never take the chat down
            return {"error": f"{name} failed: {e}"}

    # each ``_t_<name>`` is one tool

    def _t_list_open_items(self, file: str = "", kind: str = "", status: str = "open", min_amount: float = 0,
                           sort: str = "amount", limit: int = 10) -> dict:
        if not self.results["summary"]["has_run"]:
            return {"error": "Matching has not been run yet, so there are no open items."}
        rows = [e for e in self.results["exceptions"]
                if (status == "all" or e["status"] == (status or "open")) and (not kind or e["type"] == kind)
                and _same_file(e["transaction"].get("source_name"), file)
                and abs(_num(e["transaction"].get("amount")) or 0) >= (_num(min_amount) or 0)]
        rows.sort(key=(lambda e: e["transaction"].get("date") or "") if sort == "date"
                  else (lambda e: -abs(_num(e["transaction"].get("amount")) or 0)))
        limit = _clip(limit, 1, MAX_ITEMS, 10)
        total_value = round(sum(abs(_num(e["transaction"].get("amount")) or 0) for e in rows), 2)
        out = {"total": len(rows), "total_value": total_value, "shown": min(limit, len(rows)),
               "items": [_item(e) for e in rows[:limit]]}
        return _fit(out, "items")

    def _t_search_transactions(self, query: str, file: str = "", limit: int = 10) -> dict:
        q = (query or "").strip().lower()
        if not q:
            return {"error": "query is required."}
        res = self.results
        names = {s["id"]: s["name"] for s in res["sources"]}
        matched = {m["id"]: g for g in res["match_groups"] for m in g["members"]}
        open_ex = {e["transaction"]["id"]: e for e in res["exceptions"]}
        q_plain = q.replace(",", "")
        hits = []
        for t in self.store.get_transactions():
            fname = names.get(t["source_id"], t["source_id"])
            if not _same_file(fname, file):
                continue
            hay = " ".join(str(t.get(k) or "") for k in ("reference", "vendor", "description")).lower()
            if q in hay or q_plain in {f.replace(",", "") for f in _amount_forms(t.get("amount"))}:
                if t["id"] in matched:
                    state = {"state": "matched", "group": matched[t["id"]]["id"], "match_type": matched[t["id"]]["type"]}
                elif t["id"] in open_ex:
                    e = open_ex[t["id"]]
                    state = {"state": e["status"], "kind": e["type"], "why": e.get("reason")}
                else:
                    state = {"state": "no result yet" if not res["summary"]["has_run"] else "explained by a total or out of scope"}
                hits.append({"file": fname, "date": t.get("date"), "amount": t.get("amount"), "reference": t.get("reference"),
                             "name": t.get("vendor") or t.get("description"), **state})
        limit = _clip(limit, 1, MAX_ITEMS, 10)
        return _fit({"total": len(hits), "shown": min(limit, len(hits)), "transactions": hits[:limit]}, "transactions")

    def _t_get_match_groups(self, type: str = "", query: str = "", limit: int = 8) -> dict:
        if not self.results["summary"]["has_run"]:
            return {"error": "Matching has not been run yet."}
        q = (query or "").strip().lower().replace(",", "")
        groups = []
        for g in self.results["match_groups"]:
            if type and g["type"] != type:
                continue
            if q:
                hay = " ".join(" ".join(str(m.get(k) or "") for k in ("reference", "vendor", "description")) + " "
                               + " ".join(_amount_forms(m.get("amount"))) for m in g["members"]).lower().replace(",", "")
                if q not in hay:
                    continue
            groups.append({"id": g["id"], "type": g["type"], "confidence": g["confidence"],
                           "members": [_member(m) for m in g["members"][:8]], "member_count": len(g["members"])})
        limit = _clip(limit, 1, 15, 8)
        by_type: dict[str, int] = {}
        for g in groups:
            by_type[g["type"]] = by_type.get(g["type"], 0) + 1
        return _fit({"total": len(groups), "by_type": by_type, "shown": min(limit, len(groups)), "groups": groups[:limit]}, "groups")

    def _t_get_checks(self) -> dict:
        b = run_battery(self.results)
        if not b["has_run"]:
            return {"error": "Matching has not been run yet."}
        return {"passed": b["pass"], "warnings": b["warn"], "failed": b["fail"], "sign_off_gate_open": b["gate_open"],
                "blockers": b["blockers"],
                "checks": [{"check": c["check"], "status": c["status"], "severity": c["severity"], "detail": c["detail"]}
                           for c in b["checks"]]}

    def _t_list_saved_runs(self, limit: int = 5) -> dict:
        from .workflow import list_history
        signoffs = self.store.list_signoffs()
        runs = []
        for h in list_history(self.store)[:_clip(limit, 1, 10, 5)]:
            s = h.get("summary") or {}
            runs.append({"id": h["id"], "name": h["name"], "at": h.get("updated_at") or h.get("created_at"),
                         "reconciled_rate": s.get("reconciled_rate", s.get("match_rate")), "open_items": s.get("open_exceptions"),
                         "transactions": s.get("total_transactions"),
                         "sign_off": (signoffs.get(h["id"]) or {}).get("status", "pending")})
        return {"total": len(runs), "runs": runs}

    def _t_search_help(self, query: str) -> dict:
        found = knowledge.search(query or "", k=3)
        return {"sections": [{"title": s.title, "text": s.text} for s, _ in found]} if found else {"sections": [], "note": "Nothing relevant in the help."}


# a tool name -> short label for the "Based on" line under an answer
def label(name: str) -> str:
    return TOOL_LABELS.get(name, name)


_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}\b|\b\d{4,}\b")


def figures(text: str) -> set[float]:
    """Amount-like numbers in a text (1,234.56 / 1234.56 / 4800), as floats. Years and short numbers are ignored."""
    out = set()
    for m in _NUMBER.findall(text or ""):
        v = float(m.replace(",", ""))
        if "." not in m and "," not in m and 1900 <= v <= 2100:      # a year
            continue
        out.add(round(abs(v), 2))
    return out
