"""DuckDB storage for yoraito-recon."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb

from .models import Source, Transaction, MatchGroup, MatchGroupMember, Exception_


class ReconStore:
    """DuckDB-backed storage for reconciliation data."""

    def __init__(self, db_path: str | None = None):
        if db_path is None:
            db_path = str(Path.home() / ".yoraito-recon" / "data.duckdb")
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.conn = duckdb.connect(db_path)
        self._ensure_schema()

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
                raw_data JSON
            )
        """)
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

    def save_source(self, source: Source):
        imported_at = source.imported_at if source.imported_at else None
        self.conn.execute("""
            INSERT INTO sources (id, name, type, file_path, record_count, imported_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                name = ?, type = ?, file_path = ?, record_count = ?, imported_at = ?
        """, [source.id, source.name, source.type.value, source.file_path, source.record_count, imported_at,
              source.name, source.type.value, source.file_path, source.record_count, imported_at])

    def save_transactions(self, transactions: list[Transaction]):
        for t in transactions:
            self.conn.execute("""
                INSERT INTO transactions (id, source_id, date, amount, reference, vendor, description, account_code, account_name, currency, raw_data)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    source_id = ?, date = ?, amount = ?, reference = ?, vendor = ?,
                    description = ?, account_code = ?, account_name = ?, currency = ?, raw_data = ?
            """, [t.id, t.source_id, t.date, t.amount, t.reference, t.vendor, t.description,
                  t.account_code, t.account_name, t.currency, json.dumps(t.raw_data),
                  t.source_id, t.date, t.amount, t.reference, t.vendor, t.description,
                  t.account_code, t.account_name, t.currency, json.dumps(t.raw_data)])

    def save_match_groups(self, groups: list[MatchGroup]):
        for g in groups:
            self.conn.execute("""
                INSERT INTO match_groups (id, match_type, confidence, match_criteria, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    match_type = ?, confidence = ?, match_criteria = ?, status = ?
            """, [g.id, g.match_type.value, g.confidence, json.dumps(g.match_criteria),
                  g.status.value, g.created_at or None,
                  g.match_type.value, g.confidence, json.dumps(g.match_criteria), g.status.value])
            for m in g.members:
                self.conn.execute("""
                    INSERT INTO match_group_members (match_group_id, transaction_id, source_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT (match_group_id, transaction_id) DO NOTHING
                """, [g.id, m.transaction_id, m.source_id])

    def save_exceptions(self, exceptions: list[Exception_]):
        for e in exceptions:
            self.conn.execute("""
                INSERT INTO exceptions (id, transaction_id, source_id, type, suggested_matches, confidence, reason, status, resolved_by, resolved_at, resolution, ai_explanation)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (id) DO UPDATE SET
                    transaction_id = ?, source_id = ?, type = ?, suggested_matches = ?, confidence = ?,
                    reason = ?, status = ?, resolved_by = ?, resolved_at = ?, resolution = ?, ai_explanation = ?
            """, [e.id, e.transaction_id, e.source_id, e.type.value, json.dumps(e.suggested_matches),
                  e.confidence, e.reason, e.status.value, e.resolved_by, e.resolved_at, e.resolution, e.ai_explanation,
                  e.transaction_id, e.source_id, e.type.value, json.dumps(e.suggested_matches), e.confidence,
                  e.reason, e.status.value, e.resolved_by, e.resolved_at, e.resolution, e.ai_explanation])

    def get_transactions(self, source_id: str | None = None) -> list[dict]:
        if source_id:
            rows = self.conn.execute(
                "SELECT * FROM transactions WHERE source_id = ?", [source_id]
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM transactions").fetchall()
        cols = [d[0] for d in self.conn.description]
        return [dict(zip(cols, r)) for r in rows]

    def get_sources(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM sources").fetchall()
        cols = [d[0] for d in self.conn.description]
        return [dict(zip(cols, r)) for r in rows]

    def get_match_groups(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM match_groups").fetchall()
        cols = [d[0] for d in self.conn.description]
        groups = [dict(zip(cols, r)) for r in rows]
        for g in groups:
            members = self.conn.execute(
                "SELECT transaction_id, source_id FROM match_group_members WHERE match_group_id = ?",
                [g["id"]]
            ).fetchall()
            g["members"] = [{"transaction_id": m[0], "source_id": m[1]} for m in members]
        return groups

    def get_exceptions(self, status: str | None = None) -> list[dict]:
        if status:
            rows = self.conn.execute("SELECT * FROM exceptions WHERE status = ?", [status]).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM exceptions").fetchall()
        cols = [d[0] for d in self.conn.description]
        return [dict(zip(cols, r)) for r in rows]

    def close(self):
        self.conn.close()

    def query(self, sql: str) -> list[dict]:
        rows = self.conn.execute(sql).fetchall()
        cols = [d[0] for d in self.conn.description]
        return [dict(zip(cols, r)) for r in rows]
