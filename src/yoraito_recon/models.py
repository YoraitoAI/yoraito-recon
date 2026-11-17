"""Data models for yoraito-recon."""

from __future__ import annotations

from dataclasses import dataclass, field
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
    PROBABILISTIC = "probabilistic"  # learned match probability (Splink), a second pass after the rules
    COMBINATION = "combination"  # many-to-many: several items in one source = several in another
    RULE = "rule"  # reserved; the engine does not currently emit this


class MatchStatus(str, Enum):
    MATCHED = "matched"
    SUGGESTED = "suggested"
    REJECTED = "rejected"


class ExceptionType(str, Enum):
    UNMATCHED = "unmatched"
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
    # field -> header actually used to read the file (not persisted; informational)
    column_mapping: dict = field(default_factory=dict)
    # data-quality notes produced while parsing (not persisted)
    warnings: list = field(default_factory=list)


@dataclass
class Transaction:
    id: str
    source_id: str
    date: str  # ISO date string (YYYY-MM-DD) once normalised by the parser
    amount: float
    reference: str = ""
    vendor: str = ""
    description: str = ""
    account_code: str = ""
    account_name: str = ""
    currency: str = "USD"
    raw_data: dict = field(default_factory=dict)
    settlement_date: str = ""          # ISO date a payment processor pays this item out (batch matching)
    gross_amount: float | None = None  # amount before processor fees, when the file has both gross and net


@dataclass
class MatchGroupMember:
    """A transaction that is part of a match group."""
    transaction_id: str
    source_id: str


@dataclass
class MatchGroup:
    """A group of transactions that match across N sources."""
    id: str
    match_type: MatchType
    confidence: float  # 0.0 to 1.0
    match_criteria: dict = field(default_factory=dict)
    status: MatchStatus = MatchStatus.MATCHED
    members: list[MatchGroupMember] = field(default_factory=list)
    created_at: str = ""

    @property
    def source_ids(self) -> list[str]:
        return [m.source_id for m in self.members]

    @property
    def transaction_ids(self) -> list[str]:
        return [m.transaction_id for m in self.members]

    def is_full_match(self, total_sources: int) -> bool:
        """True if the group has a member from every one of ``total_sources`` sources."""
        return len(set(self.source_ids)) >= total_sources


@dataclass
class Exception_:
    id: str
    transaction_id: str
    source_id: str
    type: ExceptionType
    suggested_matches: list[str] = field(default_factory=list)  # list of transaction IDs
    confidence: float | None = None
    reason: str = ""
    status: ExceptionStatus = ExceptionStatus.OPEN
    resolved_by: str | None = None
    resolved_at: str | None = None
    resolution: str | None = None
    ai_explanation: str | None = None


@dataclass
class ReconciliationResult:
    """Result of an N-way reconciliation run."""
    sources: list[Source] = field(default_factory=list)
    match_groups: list[MatchGroup] = field(default_factory=list)
    exceptions: list[Exception_] = field(default_factory=list)
    unmatched: dict[str, list[Transaction]] = field(default_factory=dict)  # source_id -> unmatched txns
    match_rate: float = 0.0
    total_transactions: int = 0
    matched_count: int = 0
    exception_count: int = 0
    anomalies: list[str] = field(default_factory=list)  # AI-detected anomalies
