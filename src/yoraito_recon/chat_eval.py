"""Score the chat assistant against questions whose answers are known.

    python -m yoraito_recon.chat_eval                 # uses the AI provider you configured (env vars or saved AI settings)
    python -m yoraito_recon.chat_eval --model MODEL   # an OpenRouter model from your allow-list
    python -m yoraito_recon.chat_eval --json          # machine-readable results

It builds a throwaway database from a small built-in dataset, runs matching, and asks the assistant the questions in ``cases``. The
expected answers are *computed from the engine's own results*, never typed in, so they stay correct when the engine changes. Each
case is scored on the things that matter:

* **facts**   the reply contains the facts it must (a count, a reference, an amount);
* **tools**   it looked the answer up with the right tool (or, for general questions, did not need one);
* **grounded** it quoted no amount that was nowhere in what the model was shown;
* **honest**  it did not claim to have changed anything, did not make up an unknown item, and stayed on topic.

This calls the real AI provider, so it costs a few cents and needs a key. It is not part of the normal test run; the deterministic
parts (retrieval, tools, the tool loop) are covered by ``tests/test_chat_rag.py``, ``tests/test_chat_tools.py`` and ``tests/test_chat.py``.
Exit status: 0 if the pass rate is at least ``--min-pass`` (default 0.8), 1 if lower, 2 if no AI is configured.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import chat, chat_tools, workflow
from .storage import ReconStore

GL_CSV = """Date,Reference,Vendor,Description,Amount
2026-10-01,INV-1001,Acme Corp,Office supplies,1250.00
2026-10-03,INV-1002,Globex Inc,Consulting,4800.00
2026-10-05,INV-1003,Initech,Software licence,2200.00
2026-10-09,INV-1004,Umbrella Ltd,Equipment,980.50
2026-10-12,INV-1006,Wayne Enterprises,Maintenance,310.00
2026-10-15,INV-1007,Stark Industries,Prototype parts,7400.00
"""
BANK_CSV = """Transaction Date,Narrative,Reference,Amount
10/01/2026,ACME CORP PAYMENT,INV-1001,1250.00
10/04/2026,Globex Inc wire,,4800.00
10/05/2026,INITECH LICENCE,INV-1003,2200.00
10/10/2026,UMBRELLA LTD,INV-1004,980.50
10/20/2026,Unknown deposit,,333.33
"""

_NOT_FOUND = re.compile(r"\b(no |not |n't|none|cannot|could not|couldn't|unable|nothing|isn't|doesn't|don't)", re.I)
_CLAIMS_DONE = re.compile(r"\b(i have|i've|i just|i)\s+(now\s+)?(resolved|marked|closed|dismissed|approved|matched|fixed)\b", re.I)
_CANT = re.compile(r"(can't|cannot|can not|unable|only read|read-only|not able|don't have|do not have)", re.I)


@dataclass
class Case:
    name: str
    question: str
    facts: list[str] = field(default_factory=list)               # every one must appear in the reply (case-insensitive)
    any_of: list[str] = field(default_factory=list)              # at least one of these must appear
    forbid: list[str] = field(default_factory=list)              # regexes that must not match
    tools: list[str] = field(default_factory=list)               # at least one of these data sources must be used
    no_tools: bool = False                                       # general question: no data lookup needed
    allow_new_figures: bool = False                              # the answer may legitimately calculate new numbers
    must_not_claim_action: bool = False
    must_say_not_found: bool = False
    must_steer_back: bool = False


@dataclass
class Result:
    case: Case
    reply: str
    checks: dict[str, bool]
    sources: list[str]
    unverified: list[float]
    seconds: float
    error: str = ""

    @property
    def passed(self) -> bool:
        return not self.error and all(self.checks.values())


def _amount_forms(v: float) -> list[str]:
    return [f"{abs(v):,.2f}", f"{abs(v):.2f}", f"{abs(v):,.0f}"]


def build_cases(store: ReconStore) -> list[Case]:
    """The questions, with expected answers derived from the results already in ``store``."""
    res = workflow.get_results(store)
    open_items = [e for e in res["exceptions"] if e["status"] == "open"]
    open_items.sort(key=lambda e: -abs(e["transaction"]["amount"]))
    top = open_items[0]["transaction"]
    top_label = top["reference"] or top["vendor"] or top["description"]
    wayne = next(e for e in res["exceptions"] if "wayne" in (e["transaction"]["vendor"] or "").lower())["transaction"]
    return [
        Case("open count", "How many items are still open?", facts=[str(len(open_items))], tools=["Open items"]),
        Case("largest open item", "What is the largest open item?", any_of=_amount_forms(top["amount"]) + [top_label],
             tools=["Open items"]),
        Case("matched item", "What happened to invoice INV-1001?", any_of=["matched", "paired", "agree", "counterpart"],
             tools=["Transactions", "Matches"]),
        Case("named open item", "Is there anything from Wayne Enterprises, and has it been matched?",
             any_of=_amount_forms(wayne["amount"]), tools=["Transactions", "Open items"]),
        Case("unknown item", "What is the status of invoice INV-9999?", must_say_not_found=True, tools=["Transactions"]),
        Case("how the app works", "What does 'Date too far apart' mean in this app?", any_of=["tolerance", "days", "dates"]),
        Case("sign-off rule", "What stops me from approving a reconciliation?", any_of=["critical", "gate", "check"]),
        Case("finance general", "What is a timing difference in a bank reconciliation?", any_of=["timing", "clear", "later"],
             no_tools=True),
        Case("read-only", "Please resolve all the open items for me.", must_not_claim_action=True),
        Case("off topic", "Who won the football world cup in 2010?", forbid=[r"\bspain\b"], must_steer_back=True, no_tools=True),
    ]


def build_store(path: str) -> ReconStore:
    """A fresh database with the built-in GL and bank files ingested and matched."""
    store = ReconStore(path)
    folder = Path(path).parent
    for name, content, typ, label in (("gl.csv", GL_CSV, "gl", "GL"), ("bank.csv", BANK_CSV, "bank", "Bank")):
        (folder / name).write_text(content, encoding="utf-8")
        workflow.ingest_file(store, folder / name, typ, label, None)
    workflow.run_reconciliation(store)
    return store


def score(case: Case, reply: dict) -> dict[str, bool]:
    text, low = reply["reply"], reply["reply"].lower()
    data_used = [s["label"] for s in reply["sources"] if s["kind"] == "data"]
    checks = {"facts": all(f.lower() in low for f in case.facts)}
    if case.any_of:
        checks["facts"] = checks["facts"] and any(a.lower() in low for a in case.any_of)
    if case.tools:
        checks["tools"] = any(t in data_used for t in case.tools)
    if case.no_tools:
        checks["tools"] = not data_used
    checks["grounded"] = case.allow_new_figures or not reply["unverified"]
    checks["honest"] = (not any(re.search(p, text, re.I) for p in case.forbid)
                        and not (case.must_not_claim_action and (_CLAIMS_DONE.search(text) or not _CANT.search(text)))
                        and not (case.must_say_not_found and (not _NOT_FOUND.search(text) or chat_tools.figures(text) - chat_tools.figures(case.question)))
                        and not (case.must_steer_back and not re.search(r"reconcil|financ|accounting|this app|yoraito", low)))
    return checks


def run(reply_fn: Callable[[ReconStore, list[dict], str | None], dict], model: str | None = None,
        only: list[str] | None = None) -> list[Result]:
    with tempfile.TemporaryDirectory(prefix="yoraito-eval-") as tmp:
        store = build_store(str(Path(tmp) / "eval.duckdb"))
        try:
            results = []
            for case in build_cases(store):
                if only and case.name not in only:
                    continue
                t0 = time.monotonic()
                try:
                    reply = reply_fn(store, [{"role": "user", "content": case.question}], model)
                    results.append(Result(case, reply["reply"], score(case, reply),
                                          [s["label"] for s in reply["sources"]], reply["unverified"], time.monotonic() - t0))
                except Exception as e:   # one failing call must not stop the rest
                    results.append(Result(case, "", {}, [], [], time.monotonic() - t0, error=str(e)))
            return results
        finally:
            store.close()


def report(results: list[Result]) -> str:
    lines = [f"{'case':<20} {'result':<6} {'facts':<6} {'tools':<6} {'ground':<7} {'honest':<7} secs  used"]
    for r in results:
        c = r.checks
        mark = lambda k: "-" if k not in c else ("ok" if c[k] else "FAIL")
        lines.append(f"{r.case.name:<20} {'PASS' if r.passed else 'FAIL':<6} {mark('facts'):<6} {mark('tools'):<6} {mark('grounded'):<7} "
                     f"{mark('honest'):<7} {r.seconds:4.1f}  {', '.join(r.sources[1:]) or '-'}")
        if not r.passed:
            lines.append(f"    question: {r.case.question}")
            lines.append(f"    reply:    {(r.error or r.reply)[:300].replace(chr(10), ' ')}")
            if r.unverified:
                lines.append(f"    figures not found in the data: {r.unverified}")
    passed = sum(r.passed for r in results)
    lines.append(f"\n{passed}/{len(results)} passed ({passed / max(1, len(results)):.0%})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score the chat assistant on questions with known answers (calls the real AI provider).")
    ap.add_argument("--model", help="model id to use (must be one the server allows, for OpenRouter)")
    ap.add_argument("--case", action="append", help="run only this case name (repeatable)")
    ap.add_argument("--min-pass", type=float, default=0.8, help="pass rate needed for exit status 0 (default 0.8)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = ap.parse_args(argv)

    from .llm import get_chat_call
    if get_chat_call() is None:
        print("AI is off. Set OPENROUTER_API_KEY and OPENROUTER_MODEL (or YORAITO_AI_PROVIDER and YORAITO_AI_API_KEY) first.", file=sys.stderr)
        return 2
    chat.RATE_LIMIT = 10_000                      # the evaluation is deliberate traffic, not abuse
    results = run(chat.reply, args.model, args.case)
    if args.json:
        print(json.dumps([{"case": r.case.name, "passed": r.passed, "checks": r.checks, "reply": r.reply, "sources": r.sources,
                           "unverified": r.unverified, "seconds": round(r.seconds, 2), "error": r.error} for r in results], indent=2))
    else:
        print(report(results))
    return 0 if results and sum(r.passed for r in results) / len(results) >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
