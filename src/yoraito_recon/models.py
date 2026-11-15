"""Data models for yoraito-recon."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional
from enum import Enum


class SourceType(str, Enum):
    GL = "gl"
    BANK = "bank"
    SUBLEDGER = "subledger"
    PROCESSOR = "processor"


class MatchType(str, Enum):
    EXACT = "exact"
    FUZZY = "fuzzy"
    PARTIAL = "partial"
    COMBINATION = "combination"
    RULE = "rule"


class MatchStatus(str, Enum):
    MATCHED = "matched"
    SUGGESTED = "suggested"
    REJECTED = "rejected"


class ExceptionType(str, Enum):
    UNMATCHED_A = "unmatched_a"
    UNMATCHED_B = "unmatched_b"
    AMOUNT_MISMATCH = "amount_mismatch"
    DATE_MISMATCH = "date_mismatch"
    VENDOR_MISMATCH = "vendor_mismatch"


class ExceptionStatus(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


@dataclass
class Source:
    id: str
    name: str
    type: SourceType
    file_path: str | None = None
    record_count: int = 0
    imported_at: str = ""


@dataclass
class Transaction:
    id: str
    source_id: str
    date: str  # ISO date string
    amount: float
    reference: str = ""
    vendor: str = ""
    description: str = ""
    account_code: str = ""
    account_name: str = ""
    currency: str = "USD"
    raw_data: dict = field(default_factory=dict)


@dataclass
class Match:
    id: str
    source_a_id: str  # transaction id
    source_b_id: str  # transaction id
    match_type: MatchType
    confidence: float  # 0.0 to 1.0
    match_criteria: dict = field(default_factory=dict)  # {amount: true, date: true, vendor: false}
    status: MatchStatus = MatchStatus.MATCHED
    created_at: str = ""


@dataclass
class Exception_:
    id: str
    transaction_id: str
    type: ExceptionType
    suggested_match_id: str | None = None
    confidence: float | None = None
    reason: str = ""
    status: ExceptionStatus = ExceptionStatus.OPEN
    resolved_by: str | None = None
    resolved_at: str | None = None
    resolution: str | None = None


@dataclass
class COAMapping:
    id: str
    source_a_account: str
    source_b_account: str
    unified_account: str
    created_at: str = ""


@dataclass
class ReconciliationResult:
    """Result of a reconciliation run."""
    source_a: Source
    source_b: Source
    matches: list[Match] = field(default_factory=list)
    exceptions: list[Exception_] = field(default_factory=list)
    unmatched_a: list[Transaction] = field(default_factory=list)
    unmatched_b: list[Transaction] = field(default_factory=list)
    match_rate: float = 0.0
    total_a: int = 0
    total_b: int = 0
    matched_count: int = 0
    exception_count: int = 0
