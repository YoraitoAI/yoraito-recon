"""Review, sign-off and audit trail for a reconciliation.

A reconciliation is only finished when a person has looked at it and said so. Each saved run (a History entry) has a
sign-off record that moves ``pending -> submitted -> approved`` (or ``rejected`` and back), always with the name of the
person who acted and an append-only audit trail.

Rules (all enforced here, not in the UI):

* **Critical gate** - a run cannot be approved while a critical reliability check fails (``reliability.run_battery``).
* **Honest open items** - approving with items still open needs a comment saying why.
* **Reasons for negative decisions** - rejecting or reopening needs a comment.
* **Four eyes** - the record keeps who prepared (submitted) and who approved; ``four_eyes`` is ``False`` when the same
  person did both and ``None`` when nobody submitted it. It is reported, not forbidden: this is a local tool with no
  user accounts, so the name is whatever the person types.
* **Approval does not outlive the numbers** - if a new run changes the results, or an exception is resolved, dismissed
  or reopened after sign-off, the sign-off goes back to ``pending`` and says why in the audit trail.
"""

from __future__ import annotations

import hashlib
import json

from .reliability import open_items, run_battery
from .storage import ReconStore

STATUSES = ("pending", "submitted", "approved", "rejected")
ACTIONS = ("submit", "approve", "reject", "reopen")
MAX_NAME, MAX_COMMENT = 80, 1000


def _fail(message: str):
    from .workflow import ReconError
    raise ReconError(message)


# -- which run? ---------------------------------------------------------------------------------------------------

def live_history_id(store: ReconStore) -> str | None:
    """The history entry of the run whose results are currently on screen."""
    run = store.get_last_run()
    entry = store.get_history_for_run(run["id"]) if run else None
    return entry["id"] if entry else None


def resolve_history_id(store: ReconStore, history_id: str | None = None) -> str:
    hid = history_id or live_history_id(store)
    if not hid:
        _fail("Run matching first: there is nothing to sign off yet.")
    if store.get_history(hid) is None:
        _fail(f"History entry not found: {hid}")
    return hid


def results_for(store: ReconStore, history_id: str) -> dict:
    """Live results for the current run (so 'stale' is real), the saved snapshot for any older run."""
    from .workflow import get_results
    if history_id == live_history_id(store):
        return get_results(store)
    return store.get_history(history_id)["snapshot"]


def fingerprint(results: dict) -> str:
    """Hash of what a reviewer looked at: settings, matched groups and the items with no counterpart.

    Deliberately excludes exception *status* (changing that invalidates sign-off through its own rule).
    """
    groups = sorted((g["type"], tuple(sorted(m["id"] for m in g["members"]))) for g in results.get("match_groups") or [])
    excs = sorted((e["transaction"]["id"], e["type"]) for e in results.get("exceptions") or [])
    params = (results.get("summary") or {}).get("params") or {}
    return hashlib.sha256(json.dumps([params, groups, excs], sort_keys=True, default=str).encode()).hexdigest()


# -- reading ------------------------------------------------------------------------------------------------------

def _four_eyes(rec: dict) -> bool | None:
    if rec.get("status") != "approved" or not rec.get("prepared_by") or not rec.get("reviewed_by"):
        return None
    return rec["prepared_by"].strip().lower() != rec["reviewed_by"].strip().lower()


def get_signoff(store: ReconStore, history_id: str | None = None) -> dict:
    hid = resolve_history_id(store, history_id)
    rec = store.get_signoff(hid) or {"status": "pending", "prepared_by": None, "reviewed_by": None, "comment": "",
                                     "updated_at": None}
    results = results_for(store, hid)
    battery = run_battery(results)
    status = rec["status"]
    return {
        "history_id": hid, "name": store.get_history(hid)["name"], "status": status,
        "prepared_by": rec.get("prepared_by"), "reviewed_by": rec.get("reviewed_by"), "comment": rec.get("comment") or "",
        "updated_at": rec.get("updated_at"), "four_eyes": _four_eyes({**rec, "status": status}),
        "open_items": len(open_items(results)),
        "gate": {k: battery[k] for k in ("total", "pass", "warn", "fail", "critical", "gate_open", "blockers")},
        "can": {"submit": status in ("pending", "rejected"),
                "approve": status in ("pending", "submitted") and battery["gate_open"],
                "reject": status in ("submitted", "approved"),
                "reopen": status in ("submitted", "approved", "rejected")},
    }


def audit_trail(store: ReconStore, history_id: str | None = None, limit: int = 200) -> list[dict]:
    return store.get_audit(history_id, limit)


# -- acting -------------------------------------------------------------------------------------------------------

def act(store: ReconStore, action: str, reviewer: str, comment: str = "", history_id: str | None = None) -> dict:
    """Submit, approve, reject or reopen a run. Returns the new sign-off view."""
    if action not in ACTIONS:
        _fail(f"Unknown action {action!r}. Use one of: {', '.join(ACTIONS)}.")
    reviewer = (reviewer or "").strip()[:MAX_NAME]
    comment = (comment or "").strip()[:MAX_COMMENT]
    if not reviewer:
        _fail("Enter your name first: sign-off decisions are recorded against a person.")
    hid = resolve_history_id(store, history_id)
    results = results_for(store, hid)
    battery = run_battery(results)
    open_n = len(open_items(results))
    rec = store.get_signoff(hid) or {"status": "pending", "prepared_by": None, "reviewed_by": None}
    old, prepared_by, reviewed_by = rec["status"], rec.get("prepared_by"), rec.get("reviewed_by")

    if action == "submit":
        if old not in ("pending", "rejected"):
            _fail(f"Cannot submit: this reconciliation is already {old}.")
        new, prepared_by, reviewed_by = "submitted", reviewer, None
    elif action == "approve":
        if old not in ("pending", "submitted"):
            _fail(f"Cannot approve: this reconciliation is already {old}.")
        if not battery["gate_open"]:
            _fail("Cannot approve while a critical check fails: " + " | ".join(battery["blockers"]))
        if open_n and not comment:
            _fail(f"{open_n:,} item(s) are still open. Add a comment saying why you are approving anyway.")
        new, reviewed_by = "approved", reviewer
    elif action == "reject":
        if old not in ("submitted", "approved"):
            _fail(f"Cannot reject: this reconciliation is {old}. Only a submitted or approved one can be rejected.")
        if not comment:
            _fail("Say what is wrong: a rejection needs a comment.")
        new, reviewed_by = "rejected", reviewer
    else:  # reopen
        if old not in ("submitted", "approved", "rejected"):
            _fail(f"Nothing to reopen: this reconciliation is {old}.")
        if not comment:
            _fail("Say why it is being reopened: add a comment.")
        new, prepared_by, reviewed_by = "pending", None, None

    store.save_signoff(hid, new, prepared_by, reviewed_by, comment,
                       fingerprint(results) if new in ("submitted", "approved") else None)
    store.add_audit(reviewer, f"signoff.{action}", "history", hid, hid,
                    {"from": old, "to": new, "comment": comment, "open_items": open_n,
                     "checks": {k: battery[k] for k in ("pass", "warn", "fail", "critical")},
                     "four_eyes": _four_eyes({"status": new, "prepared_by": prepared_by, "reviewed_by": reviewed_by})})
    return get_signoff(store, hid)


def _reset(store: ReconStore, hid: str, rec: dict, reason: str) -> None:
    store.save_signoff(hid, "pending", None, None, "", None)
    store.add_audit("system", "signoff.auto_reset", "history", hid, hid,
                    {"from": rec["status"], "to": "pending", "reason": reason,
                     "was_prepared_by": rec.get("prepared_by"), "was_reviewed_by": rec.get("reviewed_by")})


def after_run(store: ReconStore, history_id: str, results: dict) -> None:
    """Called after every run: audit it, and drop a sign-off that was about different results."""
    s = results["summary"]
    store.add_audit("user", "run", "history", history_id, history_id,
                    {"match_rate": s.get("match_rate"), "reconciled_rate": s.get("reconciled_rate"),
                     "transactions": s.get("total_transactions"), "open_items": s.get("open_exceptions"),
                     "params": s.get("params")})
    rec = store.get_signoff(history_id)
    if rec and rec["status"] in ("submitted", "approved") and rec.get("results_hash") != fingerprint(results):
        _reset(store, history_id, rec, "A new run changed the results that were reviewed.")


def invalidate_if_signed(store: ReconStore, reason: str) -> None:
    """The live run's reviewed content changed (e.g. an exception was resolved): the sign-off no longer applies."""
    hid = live_history_id(store)
    rec = store.get_signoff(hid) if hid else None
    if rec and rec["status"] in ("submitted", "approved"):
        _reset(store, hid, rec, reason)


# -- exception comments -------------------------------------------------------------------------------------------

def _exception_exists(store: ReconStore, exception_id: str) -> bool:
    if store.get_exception(exception_id) is not None:
        return True
    if exception_id.startswith("auto_"):          # an item with no counterpart that older runs did not list as an exception
        return bool(store.conn.execute("SELECT 1 FROM transactions WHERE id = ?", [exception_id[5:]]).fetchall())
    return False


def add_comment(store: ReconStore, exception_id: str, author: str, comment: str) -> dict:
    comment = (comment or "").strip()[:MAX_COMMENT]
    author = (author or "").strip()[:MAX_NAME]
    if not comment:
        _fail("A comment cannot be empty.")
    if not author:
        _fail("Enter your name first: comments are recorded against a person.")
    if not _exception_exists(store, exception_id):
        _fail(f"Exception not found: {exception_id}")
    entry = store.add_comment(exception_id, author, comment)
    store.add_audit(author, "exception.comment", "exception", exception_id, live_history_id(store), {"comment": comment})
    return entry


def list_comments(store: ReconStore, exception_id: str) -> list[dict]:
    return store.get_comments(exception_id)
