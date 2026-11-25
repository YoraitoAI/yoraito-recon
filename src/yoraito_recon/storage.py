"""DuckDB storage for yoraito-recon.

The database is a single local file. Its location is, in priority order:
1. the ``db_path`` argument,
2. the ``YORAITO_DB_PATH`` environment variable,
3. ``~/.yoraito-recon/data.duckdb``.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, date
from pathlib import Path
from typing import Any

import duckdb

from .models import Source, Transaction, MatchGroup, Exception_

# Columns stored as JSON text that are decoded when read back.
_JSON_COLUMNS = {"raw_data", "match_criteria", "suggested_matches", "params", "summary", "sources", "snapshot", "detail"}


def default_db_path() -> str:
    env = os.environ.get("YORAITO_DB_PATH", "").strip()
    if env:
        return env
    return str(Path.home() / ".yoraito-recon" / "data.duckdb")


def _clean_row(row: dict) -> dict:
    """Make a DB row JSON-friendly: decode JSON columns, stringify timestamps."""
    out = {}
    for k, v in row.items():
        if k in _JSON_COLUMNS and isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                pass
        elif isinstance(v, (datetime, date)):
            v = v.isoformat()
        out[k] = v
    return out


class ReconStore:
    """DuckDB-backed storage for reconciliation data."""

    def __init__(self, db_path: str | None = None):
        if db_path is None:
            db_path = default_db_path()
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.conn = duckdb.connect(db_path)
        self._ensure_schema()

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "ReconStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self):
        self.conn.close()

    # -- schema ------------------------------------------------------------

    def _ensure_schema(self):
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                id VARCHAR PRIMARY KEY,
                name VARCHAR NOT NULL,
                type VARCHAR NOT NULL,
                file_path VARCHAR,
                record_count INTEGER DEFAULT 0,
                imported_at TIMESTAMP
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id VARCHAR PRIMARY KEY,
                source_id VARCHAR NOT NULL,
                date VARCHAR NOT NULL,
                amount DOUBLE NOT NULL,
                reference VARCHAR DEFAULT '',
                vendor VARCHAR DEFAULT '',
                description VARCHAR DEFAULT '',
                account_code VARCHAR DEFAULT '',
                account_name VARCHAR DEFAULT '',
                currency VARCHAR DEFAULT 'USD',
                raw_data JSON,
                settlement_date VARCHAR DEFAULT '',
                gross_amount DOUBLE
            )
        """)
        # databases created before these columns existed
        self.conn.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS settlement_date VARCHAR DEFAULT ''")
        self.conn.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS gross_amount DOUBLE")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS match_groups (
                id VARCHAR PRIMARY KEY,
                match_type VARCHAR NOT NULL,
                confidence DOUBLE NOT NULL,
                match_criteria JSON,
                status VARCHAR DEFAULT 'matched',
                created_at TIMESTAMP
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS match_group_members (
                match_group_id VARCHAR NOT NULL,
                transaction_id VARCHAR NOT NULL,
                source_id VARCHAR NOT NULL,
                PRIMARY KEY (match_group_id, transaction_id)
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS exceptions (
                id VARCHAR PRIMARY KEY,
                transaction_id VARCHAR NOT NULL,
                source_id VARCHAR NOT NULL,
                type VARCHAR NOT NULL,
                suggested_matches JSON,
                confidence DOUBLE,
                reason VARCHAR,
                status VARCHAR DEFAULT 'open',
                resolved_by VARCHAR,
                resolved_at TIMESTAMP,
                resolution VARCHAR,
                ai_explanation VARCHAR
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                id VARCHAR PRIMARY KEY,
                ran_at TIMESTAMP NOT NULL,
                params JSON,
                summary JSON
            )
        """)
        # Permanent record of every reconciliation: survives "start new" / reset of the working data.
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id VARCHAR PRIMARY KEY,
                name VARCHAR NOT NULL,
                run_id VARCHAR,
                created_at TIMESTAMP NOT NULL,
                updated_at TIMESTAMP,
                signature VARCHAR,
                params JSON,
                summary JSON,
                sources JSON,
                snapshot JSON
            )
        """)
        # Governance: who did what (append-only), the review decision per saved run, and notes on exceptions.
        # None of these is cleared by "New reconciliation": they belong to the saved runs in History.
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id VARCHAR PRIMARY KEY,
                "at" TIMESTAMP NOT NULL,
                actor VARCHAR,
                action VARCHAR NOT NULL,
                target_type VARCHAR,
                target_id VARCHAR,
                history_id VARCHAR,
                detail JSON
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS signoffs (
                history_id VARCHAR PRIMARY KEY,
                status VARCHAR NOT NULL,
                prepared_by VARCHAR,
                reviewed_by VARCHAR,
                comment VARCHAR,
                results_hash VARCHAR,
                updated_at TIMESTAMP NOT NULL
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS exception_comments (
                id VARCHAR PRIMARY KEY,
                exception_id VARCHAR NOT NULL,
                author VARCHAR,
                comment VARCHAR NOT NULL,
                "at" TIMESTAMP NOT NULL
            )
        """)

    # -- transaction helper -----------------------------------------------

    def _in_transaction(self, fn) -> None:
        self.conn.begin()
        try:
            fn()
        except Exception:
            self.conn.rollback()
            raise
        else:
            self.conn.commit()

    # -- writes ------------------------------------------------------------

    def _insert_rows(self, table: str, columns: list[str], rows: list[list], chunk: int = 300) -> None:
        """Bulk ``INSERT OR REPLACE`` using multi-row VALUES (DuckDB's executemany is orders of magnitude slower)."""
        if not rows:
            return
        placeholder = "(" + ", ".join("?" * len(columns)) + ")"
        for i in range(0, len(rows), chunk):
            part = rows[i:i + chunk]
            self.conn.execute(
                f"INSERT OR REPLACE INTO {table} ({', '.join(columns)}) VALUES " + ", ".join([placeholder] * len(part)),
                [v for row in part for v in row])

    def save_source(self, source: Source):
        imported_at = source.imported_at if source.imported_at else None
        self.conn.execute(
            "INSERT OR REPLACE INTO sources (id, name, type, file_path, record_count, imported_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [source.id, source.name, source.type.value, source.file_path, source.record_count, imported_at],
        )

    def save_transactions(self, transactions: list[Transaction]):
        if not transactions:
            return
        rows = [
            [t.id, t.source_id, t.date, t.amount, t.reference, t.vendor, t.description,
             t.account_code, t.account_name, t.currency, json.dumps(t.raw_data, default=str),
             t.settlement_date, t.gross_amount]
            for t in transactions
        ]
        self._in_transaction(lambda: self._insert_rows(
            "transactions",
            ["id", "source_id", "date", "amount", "reference", "vendor", "description", "account_code", "account_name",
             "currency", "raw_data", "settlement_date", "gross_amount"], rows))

    def save_match_groups(self, groups: list[MatchGroup]):
        if not groups:
            return
        group_rows = [
            [g.id, g.match_type.value, g.confidence, json.dumps(g.match_criteria),
             g.status.value, g.created_at or None]
            for g in groups
        ]
        member_rows = [[g.id, m.transaction_id, m.source_id] for g in groups for m in g.members]

        def _write():
            self._insert_rows("match_groups", ["id", "match_type", "confidence", "match_criteria", "status", "created_at"],
                              group_rows)
            self._insert_rows("match_group_members", ["match_group_id", "transaction_id", "source_id"], member_rows)

        self._in_transaction(_write)

    def save_exceptions(self, exceptions: list[Exception_]):
        if not exceptions:
            return
        rows = [
            [e.id, e.transaction_id, e.source_id, e.type.value, json.dumps(e.suggested_matches),
             e.confidence, e.reason, e.status.value, e.resolved_by, e.resolved_at or None,
             e.resolution, e.ai_explanation]
            for e in exceptions
        ]
        self._in_transaction(lambda: self._insert_rows(
            "exceptions",
            ["id", "transaction_id", "source_id", "type", "suggested_matches", "confidence", "reason", "status",
             "resolved_by", "resolved_at", "resolution", "ai_explanation"], rows))

    def save_run(self, run_id: str, ran_at: str, params: dict, summary: dict):
        self.conn.execute(
            "INSERT OR REPLACE INTO runs (id, ran_at, params, summary) VALUES (?, ?, ?, ?)",
            [run_id, ran_at, json.dumps(params), json.dumps(summary)],
        )

    def resolve_exception(self, exception_id: str, status: str, resolution: str | None = None,
                          resolved_by: str | None = None) -> bool:
        """Set an exception's status ('open', 'resolved' or 'dismissed'). Returns False if not found."""
        if status not in ("open", "resolved", "dismissed"):
            raise ValueError(f"Invalid status: {status!r} (use open, resolved or dismissed)")
        if self.get_exception(exception_id) is None:
            return False
        if status == "open":
            self.conn.execute(
                "UPDATE exceptions SET status = 'open', resolved_by = NULL, resolved_at = NULL, resolution = NULL "
                "WHERE id = ?", [exception_id])
        else:
            self.conn.execute(
                "UPDATE exceptions SET status = ?, resolved_by = ?, resolved_at = ?, resolution = ? WHERE id = ?",
                [status, resolved_by or "user", datetime.now().isoformat(), resolution or "", exception_id])
        return True

    # -- history -----------------------------------------------------------

    def save_history(self, entry: dict) -> None:
        """Insert or replace a history entry (keys: id, name, run_id, created_at, updated_at,
        signature, params, summary, sources, snapshot)."""
        self.conn.execute(
            "INSERT OR REPLACE INTO history (id, name, run_id, created_at, updated_at, signature, params, "
            "summary, sources, snapshot) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [entry["id"], entry["name"], entry.get("run_id"), entry["created_at"], entry.get("updated_at"),
             entry.get("signature"), json.dumps(entry.get("params") or {}), json.dumps(entry.get("summary") or {}),
             json.dumps(entry.get("sources") or [], default=str), json.dumps(entry.get("snapshot") or {}, default=str)])

    def list_history(self) -> list[dict]:
        """All history entries, newest first, without the (large) snapshot."""
        return self._fetch("SELECT id, name, run_id, created_at, updated_at, signature, params, summary, sources "
                           "FROM history ORDER BY created_at DESC, id DESC")

    def get_history(self, history_id: str) -> dict | None:
        rows = self._fetch("SELECT * FROM history WHERE id = ?", [history_id])
        return rows[0] if rows else None

    def find_history(self, signature: str, params: dict) -> dict | None:
        """Most recent entry for the same sources + settings (used to avoid duplicate entries)."""
        for row in self._fetch("SELECT id, params, signature FROM history WHERE signature = ? "
                               "ORDER BY created_at DESC, id DESC", [signature]):
            if row["params"] == params:
                return row
        return None

    def get_history_for_run(self, run_id: str) -> dict | None:
        rows = self._fetch("SELECT * FROM history WHERE run_id = ? ORDER BY created_at DESC LIMIT 1", [run_id])
        return rows[0] if rows else None

    def rename_history(self, history_id: str, name: str) -> bool:
        if self.get_history(history_id) is None:
            return False
        self.conn.execute("UPDATE history SET name = ? WHERE id = ?", [name, history_id])
        return True

    def delete_history(self, history_id: str | None = None) -> int:
        """Delete one history entry, or all of them when ``history_id`` is None. Returns the count removed."""
        if history_id is None:
            n = self.conn.execute("SELECT COUNT(*) FROM history").fetchone()[0]
            self.conn.execute("DELETE FROM history")
            self.conn.execute("DELETE FROM signoffs")
            return n
        if self.get_history(history_id) is None:
            return 0
        self.conn.execute("DELETE FROM history WHERE id = ?", [history_id])
        self.conn.execute("DELETE FROM signoffs WHERE history_id = ?", [history_id])
        return 1

    # -- governance: audit trail, sign-off, comments -------------------------

    def add_audit(self, actor: str, action: str, target_type: str = "", target_id: str = "",
                  history_id: str | None = None, detail: dict | None = None) -> dict:
        """Append one entry to the audit trail. Entries are never updated or deleted individually."""
        now = datetime.now()
        entry_id = f"aud_{now.strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:6]}"
        self.conn.execute(
            "INSERT INTO audit_log (id, \"at\", actor, action, target_type, target_id, history_id, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [entry_id, now, actor or "user", action, target_type, target_id, history_id,
             json.dumps(detail or {}, default=str)])
        return {"id": entry_id, "at": now.isoformat(), "actor": actor or "user", "action": action,
                "target_type": target_type, "target_id": target_id, "history_id": history_id, "detail": detail or {}}

    def get_audit(self, history_id: str | None = None, limit: int = 200) -> list[dict]:
        """Newest first. With ``history_id``: that run's entries only."""
        limit = max(1, min(int(limit), 5000))
        if history_id:
            return self._fetch("SELECT * FROM audit_log WHERE history_id = ? ORDER BY \"at\" DESC, id DESC LIMIT ?",
                               [history_id, limit])
        return self._fetch("SELECT * FROM audit_log ORDER BY \"at\" DESC, id DESC LIMIT ?", [limit])

    def get_signoff(self, history_id: str) -> dict | None:
        rows = self._fetch("SELECT * FROM signoffs WHERE history_id = ?", [history_id])
        return rows[0] if rows else None

    def list_signoffs(self) -> dict[str, dict]:
        return {r["history_id"]: r for r in self._fetch("SELECT * FROM signoffs")}

    def save_signoff(self, history_id: str, status: str, prepared_by: str | None, reviewed_by: str | None,
                     comment: str, results_hash: str | None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO signoffs (history_id, status, prepared_by, reviewed_by, comment, results_hash, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [history_id, status, prepared_by, reviewed_by, comment, results_hash, datetime.now()])

    def add_comment(self, exception_id: str, author: str, comment: str) -> dict:
        now = datetime.now()
        cid = f"cmt_{now.strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:6]}"
        self.conn.execute("INSERT INTO exception_comments (id, exception_id, author, comment, \"at\") VALUES (?, ?, ?, ?, ?)",
                          [cid, exception_id, author or "user", comment, now])
        return {"id": cid, "exception_id": exception_id, "author": author or "user", "comment": comment,
                "at": now.isoformat()}

    def get_comments(self, exception_id: str) -> list[dict]:
        return self._fetch("SELECT * FROM exception_comments WHERE exception_id = ? ORDER BY \"at\", id", [exception_id])

    def comment_counts(self) -> dict[str, int]:
        return {r["exception_id"]: r["n"] for r in
                self._fetch("SELECT exception_id, COUNT(*) AS n FROM exception_comments GROUP BY exception_id")}

    def save_ai_explanation(self, exception_id: str, explanation: str) -> None:
        self.conn.execute("UPDATE exceptions SET ai_explanation = ? WHERE id = ?", [explanation, exception_id])

    # -- deletes -----------------------------------------------------------

    def clear_results(self) -> None:
        """Delete all match results (groups, members, exceptions, runs). Sources/transactions are kept."""
        def _clear():
            for table in ("match_group_members", "match_groups", "exceptions", "runs"):
                self.conn.execute(f"DELETE FROM {table}")
        self._in_transaction(_clear)

    def delete_source(self, source_id: str) -> bool:
        """Delete a source and its transactions. Match results become invalid, so they are cleared too."""
        if not self.conn.execute("SELECT 1 FROM sources WHERE id = ?", [source_id]).fetchall():
            return False

        def _delete():
            self.conn.execute("DELETE FROM transactions WHERE source_id = ?", [source_id])
            self.conn.execute("DELETE FROM sources WHERE id = ?", [source_id])
            for table in ("match_group_members", "match_groups", "exceptions", "runs"):
                self.conn.execute(f"DELETE FROM {table}")
        self._in_transaction(_delete)
        return True

    def reset_all(self, include_history: bool = True) -> None:
        """Delete the working data (sources, transactions, results) and, by default, the history too."""
        def _reset():
            tables = ["match_group_members", "match_groups", "exceptions", "runs", "transactions", "sources"]
            if include_history:
                tables += ["history", "signoffs", "audit_log", "exception_comments"]
            for table in tables:
                self.conn.execute(f"DELETE FROM {table}")
        self._in_transaction(_reset)

    # -- reads -------------------------------------------------------------

    def _fetch(self, sql: str, params: list[Any] | None = None) -> list[dict]:
        cur = self.conn.execute(sql, params or [])
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        return [_clean_row(dict(zip(cols, r))) for r in rows]

    def get_transactions(self, source_id: str | None = None) -> list[dict]:
        if source_id:
            return self._fetch("SELECT * FROM transactions WHERE source_id = ? ORDER BY id", [source_id])
        return self._fetch("SELECT * FROM transactions ORDER BY id")

    def get_sources(self) -> list[dict]:
        return self._fetch("SELECT * FROM sources ORDER BY imported_at, id")

    def get_match_groups(self) -> list[dict]:
        groups = self._fetch("SELECT * FROM match_groups ORDER BY confidence DESC, id")
        members_by_group: dict[str, list[dict]] = {}
        for m in self._fetch("SELECT match_group_id, transaction_id, source_id FROM match_group_members"):
            members_by_group.setdefault(m["match_group_id"], []).append(
                {"transaction_id": m["transaction_id"], "source_id": m["source_id"]})
        for g in groups:
            g["members"] = members_by_group.get(g["id"], [])
        return groups

    def get_exceptions(self, status: str | None = None) -> list[dict]:
        if status:
            return self._fetch("SELECT * FROM exceptions WHERE status = ? ORDER BY id", [status])
        return self._fetch("SELECT * FROM exceptions ORDER BY id")

    def get_exception(self, exception_id: str) -> dict | None:
        rows = self._fetch("SELECT * FROM exceptions WHERE id = ?", [exception_id])
        return rows[0] if rows else None

    def get_last_run(self) -> dict | None:
        rows = self._fetch("SELECT * FROM runs ORDER BY ran_at DESC, id DESC LIMIT 1")
        return rows[0] if rows else None

    def query(self, sql: str) -> list[dict]:
        return self._fetch(sql)
