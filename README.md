# PRD: yoraito-recon

## Overview

**Product:** yoraito-recon
**Alternative to:** BlackLine, Trintech
**Category:** Account Reconciliation
**License:** MIT (open source)
**Status:** Draft
**Target Release:** v1.0.0

## Product Vision

yoraito-recon is an open-source, local-first account reconciliation engine that matches transactions across multiple sources (GL, bank, subledger) with fuzzy matching, partial payments, and exception reporting. No per-user fees. No data leaving the machine. Every match has an explanation.

## Primary Value Proposition

- **No Per-User Fees:** Free and open source. BlackLine charges $77K/year average.
- **Fuzzy Matching:** Match on amount + date + reference with configurable tolerance. Not just exact matches.
- **Partial Payments:** Handle split transactions, partial payments, and multi-invoice payments.
- **Exception Reporting:** Flag unmatched items with suggested matches and confidence scores.
- **Evidence Trail:** Every match has: source records, match criteria, confidence score, approval.
- **Local-First:** Financial data stays on your machine.

## AI Integration (Embedded AI Agent)

### What is the AI Agent?

The AI agent is the embedded intelligence layer that ships with every Yoraito micro-solution. It is not a separate product — it is the intelligence layer inside each tool. AI helps users interact with the tool through natural language, proposes actions, explains results, and guides workflows.

### Model Flexibility

The AI agent works with **whatever model the user has configured**:
- **Local models:** Ollama, MLX (Apple Silicon), vLLM, llama.cpp
- **Cloud models:** OpenAI, Anthropic, Google, OpenRouter, or any OpenAI-compatible endpoint
- **No model lock-in:** The user chooses. AI adapts to the model's capabilities.

### How AI is Embedded

- **In-app chat panel:** A sidebar or floating chat widget in the web UI
- **MCP server:** The AI agent can be invoked via MCP from any AI client (Claude, Cursor, OpenCode)
- **CLI:** The AI agent can be invoked from the command line for scripting and automation
- **Context-aware:** The AI agent has access to the app's data, state, and available operations

### AI Boundary (Non-Negotiable)

- **AI proposes, code executes.** The AI agent never calculates numbers. It proposes actions, suggests categorizations, drafts explanations. The deterministic code executes.
- **No AI-generated numbers.** Every number in the output comes from code/SQL, not from the LLM.
- **Human approval for writes.** The AI agent can propose writes but a human must approve before execution.
- **Evidence trail.** Every AI action is logged with: input, proposed action, approval status, execution result.

### AI Capabilities

The AI agent can:
- Answer questions about the data
- Propose actions ("I found 3 unmatched items. Want me to suggest matches?")
- Guide workflows ("To reconcile, first upload your bank statement, then...")
- Explain results ("Revenue was 12% over budget because of 3 large deals in Q3")
- Draft reports ("Here is a draft variance commentary for the board pack")
- Invoke MCP tools on behalf of the user

The AI agent cannot:
- Calculate numbers (code does that)
- Approve its own actions (human does that)
- Modify data without approval (trust rail enforces this)
- Access data outside the app's scope

### Technical Implementation

- **Model configuration:** Environment variable or config file. Supports any OpenAI-compatible endpoint.
- **Prompt management:** System prompt + app-specific context (data schema, available tools, current state)
- **Tool calling:** The AI agent invokes MCP tools via the app's MCP server
- **Streaming:** Responses stream to the UI for real-time feedback
- **Fallback:** If no model is configured, AI features are disabled but the app works normally

### AI Agent in the Architecture

The AI agent sits alongside the core engine, not on top of it:

```
+-----------------------------------------------------------------------------+
|                    APP ARCHITECTURE WITH AI AGENT                            |
+-----------------------------------------------------------------------------+

  +-------------------+     +-------------------+     +-------------------+
  |   Core Engine     |     |   AI Agent        |     |   MCP Server      |
  |   (deterministic) |<--->|   (proposes)      |<--->|   (tools)         |
  +-------------------+     +-------------------+     +-------------------+
         |                          |                          |
         v                          v                          v
  +-----------------------------------------------------------------------------+
  |                    LOCAL STORAGE (DuckDB on Parquet)                         |
  +-----------------------------------------------------------------------------+
```

The AI agent reads from storage, proposes actions, and invokes MCP tools. The core engine executes. Storage is the single source of truth.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         YORAITO-RECON ARCHITECTURE                          │
└─────────────────────────────────────────────────────────────────────────────┘

  ┌───────────────────────┐     ┌───────────────────────┐
  │ Source A (GL)         │     │ Source B (Bank)       │
  │ CSV/Excel/API         │     │ CSV/Excel/API         │
  └───────────┬───────────┘     └───────────┬───────────┘
              │                              │
              ▼                              ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│               LOCAL RUNTIME (Python FastAPI)                                │
│                                                                             │
│ ┌───────────────────┐    ┌────────────────────┐    ┌─────────────────────┐ │
│ │ Data Ingestion    │    │ Matching Engine    │    │ Exception Reporter  │ │
│ │ (parse + validate)│    │ (exact + fuzzy)    │    │ (unmatched + score) │ │
│ └───────────────────┘    └────────────────────┘    └─────────────────────┘ │
│ ┌───────────────────┐    ┌────────────────────┐    ┌─────────────────────┐ │
│ │ COA Mapper        │    │ Partial Payment    │    │ Evidence Generator  │ │
│ │ (account mapping) │    │ Handler            │    │ (match audit trail) │ │
│ └───────────────────┘    └────────────────────┘    └─────────────────────┘ │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         LOCAL STORAGE (DuckDB on Parquet)                   │
│ path: ~/.yoraito-recon/data/                                                │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                        │
                                        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         MCP SERVER (localhost)                              │
│ Exposes recon operations as MCP tools with skills                           │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                        │
                    ┌───────────────────┴───────────────────┐
                    ▼                                       ▼
┌──────────────────────────────────────┐┌─────────────────────────────────────┐
│ Web UI (React + Tailwind)            ││ CLI / MCP Client                    │
│ (Browser-based, local)               ││ (Claude, Cursor, OpenCode)          │
└──────────────────────────────────────┘└─────────────────────────────────────┘
```

## Existing Open-Source to Extend

### Existing open-source (VERIFIED)

| Project | License | Stars | Last Updated | What it does | Usable? |
|---|---|---|---|---|---|
| OpenRec | MIT | 26 | Oct 2026 | Blazingly fast reconciliation engine (Rust) | Yes - MIT, usable |
| InvoiceReconciler | GPL-3.0 | N/A | N/A | Invoice reconciliation (React + FastAPI) | Study only (GPL) |
| Settler | Open source | N/A | N/A | Rules-based reconciliation | Study only |

### Build approach
Build from scratch, but study OpenRec (MIT, Rust) for matching algorithm patterns. Your own endgame reconciliation work and test data (from Finadvantage) are a better start. Study InvoiceReconciler's column mapping UI but do not copy code (GPL).

## Core Functional Requirements

### 1. Account Reconciliations (from BlackLine)
- Automate load of reconciliation supporting items
- Standardization and consistency across reconciliations
- Auto-reconciliation rules (match where accounts tie out)
- Standardized reconciliation templates
- Real-time dashboards (status, timeliness, quality)
- Prevent errors by eliminating version control challenges
- Deploy AI digital worker for end-to-end reconciliation preparation

### 2. Transaction Matching (from BlackLine)
- Ingest and transform high volumes of transaction-level data
- Sources: ERPs, banks, payroll providers, revenue, lease accounting, procurement
- Flexible, easy-to-use rule-based automation
- Enhance control and reduce risk of process breakdowns
- Automatically compare and match transactions
- Send reconciling items to account reconciliations
- Automatically create adjusting journal entries from matching results

### 3. Journal Entry (from BlackLine)
- Unify data from ERPs, third-party sources
- Automatically create journal entries
- Post directly to ERP (eliminate spreadsheet-dependent manual processes)
- Generate journals from supporting items on reconciliations
- Topside entries for consolidation
- Raw data feed processing
- Account validations, threshold-based approvals
- End-to-end audit trails (data imports, journal postings, user access)

### 4. Journals Risk Analyser (from BlackLine)
- End-to-end visibility into journal entries across all ERPs
- AI-enabled insights (proactively identify anomalies, unusual patterns, financial risks)
- Single unified view across global organization

### 5. Account Analysis (from BlackLine)
- Continuous monitoring of transaction-level details
- Automatically identify potential risks and exceptions
- Free resources from manual review of large transaction volumes
- Real-time insights and integration with account reconciliations
- Proactive approach to financial analysis

### 6. Consolidation (from BlackLine)
- Eliminate spreadsheet-dependent consolidation
- Fully user-configurable automation for balance aggregation
- Ownership interest calculations
- Intercompany transaction handling
- Topside adjustment tracking
- System certification
- Account roll-up (group accounts, reconcile at any level)
- Real-time dashboards and reports

### 7. Smart Close for SAP (from BlackLine)
- Limit manual touchpoints
- Exception-based close management
- Coordinate processes from HQ to local entities
- Global consistency with local flexibility
- Centralized platform for seamless continuous close

### 8. Matching Engine (yoraito-recon specific)
- Phase 1: Exact match (shared reference/invoice number, 100% confidence)
- Phase 2: Fuzzy match (amount + date + vendor, configurable tolerance)
- Phase 3: Partial payment handling (one payment → multiple invoices)
- Phase 4: Combination matching (multiple small → one large)
- Phase 5: Rule-based matching (user-defined rules)

### 9. Exception Reporting
- Unmatched items (in source A only, in source B only)
- Amount mismatches (matched reference but different amount)
- Date mismatches (matched reference but different date)
- Suggested matches with confidence scores
- Exception categories: missing, duplicate, amount variance, date variance, vendor mismatch

### 10. COA Mapping
- Map accounts between sources (drag-and-drop UI)
- Auto-suggest based on account name similarity
- Save and reuse mapping templates

### 11. Evidence
- Every match has: source records, match criteria, confidence score, timestamp
- Every exception has: unmatched records, suggested matches, reason
- Exportable evidence pack (JSON/ZIP) for audit
- Hash of every record for integrity verification

## User Journeys

### Journey 1: Reconcile bank to GL
1. Accountant exports GL transactions (CSV) and bank statement (CSV)
2. Opens yoraito-recon
3. Uploads both files
4. System auto-detects columns (date, amount, reference, vendor)
5. Accountant confirms column mapping
6. System runs matching: Phase 1 (exact) → Phase 2 (fuzzy) → Phase 3 (partial)
7. System shows: 45 matched, 3 unmatched in GL, 2 unmatched in bank
8. Accountant reviews exceptions: 2 are timing differences, 1 is a missing entry
9. Accountant creates journal entry for missing entry
10. Re-runs reconciliation: 48 matched, 0 unmatched
11. Exports reconciliation report with evidence

### Journey 2: Multi-source reconciliation
1. Controller has: GL, bank, subledger (AR), and payment processor (Stripe)
2. Uploads all 4 sources
3. System matches across all sources
4. System shows: which transactions appear in which sources
5. Controller identifies: 2 transactions in Stripe but not in GL (missing entries)
6. Controller creates journal entries
7. Re-runs: all sources reconciled

### Journey 3: Partial payment handling
1. Invoice #1234 for $1,000
2. Customer pays $400 (partial)
3. System matches: $400 payment → $1,000 invoice (partial match)
4. System shows: invoice balance $600 remaining
5. Customer pays $600 (second partial)
6. System matches: $600 payment → $600 remaining balance
7. System shows: invoice fully paid

### Journey 4: Monthly reconciliation review
1. Controller opens yoraito-recon
2. Views reconciliation summary for the month
3. System shows: match rate 98%, 5 exceptions
4. Controller drills down to exceptions
5. Controller resolves each exception
6. Controller exports evidence pack for audit

---

## Technical Architecture Specifications

### Technology Stack

- **Backend:** Python (FastAPI) — matching algorithms are Python-native
- **Database:** DuckDB (local, on Parquet files) — no Postgres needed
- **Matching:** Custom Python (fuzzy matching, Levenshtein, partial payments)
- **Frontend:** React + Tailwind
- **MCP Server:** Python (FastMCP)
- **Desktop Wrapper (Optional):** Tauri v2

### Data Schema

```sql
CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL, -- gl, bank, subledger, processor
    file_path TEXT,
    record_count INTEGER,
    imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE transactions (
    id TEXT PRIMARY KEY,
    source_id TEXT REFERENCES sources(id),
    date DATE NOT NULL,
    amount DECIMAL(18,4) NOT NULL,
    reference TEXT,
    vendor TEXT,
    description TEXT,
    account_code TEXT,
    account_name TEXT,
    currency VARCHAR(3) DEFAULT 'USD',
    raw_data JSON
);

CREATE TABLE matches (
    id TEXT PRIMARY KEY,
    source_a_id TEXT REFERENCES transactions(id),
    source_b_id TEXT REFERENCES transactions(id),
    match_type TEXT NOT NULL, -- exact, fuzzy, partial, combination, rule
    confidence REAL NOT NULL, -- 0.0 to 1.0
    match_criteria JSON NOT NULL, -- {amount: true, date: true, vendor: false}
    status TEXT DEFAULT 'matched', -- matched, suggested, rejected
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE exceptions (
    id TEXT PRIMARY KEY,
    transaction_id TEXT REFERENCES transactions(id),
    type TEXT NOT NULL, -- unmatched_a, unmatched_b, amount_mismatch, date_mismatch, vendor_mismatch
    suggested_match_id TEXT REFERENCES transactions(id),
    confidence REAL,
    reason TEXT,
    status TEXT DEFAULT 'open', -- open, resolved, dismissed
    resolved_by TEXT,
    resolved_at TIMESTAMP,
    resolution TEXT
);

CREATE TABLE coa_mappings (
    id TEXT PRIMARY KEY,
    source_a_account TEXT NOT NULL,
    source_b_account TEXT NOT NULL,
    unified_account TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

### Data Flow

```
[ Source A (GL) ]     [ Source B (Bank) ]
       │                      │
       │ 1. Import (CSV/Excel/API)
       ▼                      ▼
[ Data Ingestion Engine ]
       │
       │ 2. Parse, validate, store in Parquet
       ▼
[ Matching Engine ]
       │
       │ 3. Phase 1: Exact match (reference)
       │ 4. Phase 2: Fuzzy match (amount + date + vendor)
       │ 5. Phase 3: Partial payment handling
       │ 6. Phase 4: Combination matching
       │ 7. Phase 5: Rule-based matching
       ▼
[ Exception Reporter ]
       │
       │ 8. Flag unmatched, suggest matches, score confidence
       ▼
[ DuckDB Storage ]
       │
       │ 9. Store transactions, matches, exceptions
       ▼
[ MCP Server ]
       │
       │ 10. Expose as MCP tools for AI agents
       ▼
[ Report Generator ]
       │
       │ 11. Reconciliation report + evidence pack
       ▼
[ Evidence Export ]
       │
       │ 12. JSON/ZIP with matches, exceptions, audit trail, hashes
```

## Security & Data Compliance

- **Local-First:** Financial data stays on your machine. No cloud upload.
- **Zero Telemetry:** No usage data collected or transmitted.
- **No Cloud Dependency:** Works fully offline.
- **Data Ownership:** Parquet files are the single source of truth.
- **AI Boundary:** AI suggests matches and explains exceptions. Code executes matching. No AI-generated match decisions.

## MCP Tools

- `recon.ingest` — import source data (CSV/Excel/API)
- `recon.match` — run matching engine
- `recon.exceptions` — list exceptions with suggested matches
- `recon.resolve` — resolve an exception
- `recon.coa_map` — manage COA mapping rules
- `recon.report` — generate reconciliation report
- `recon.export` — export evidence pack (JSON/ZIP)
- `recon.lineage` — query match lineage

## Skills

- `yoraito-recon.md` — teaches AI agent the reconciliation workflow: ingest → match → review exceptions → resolve → report → export

## Development Roadmap

### Phase 1: Core
- [ ] Data model + DuckDB schema
- [ ] Data ingestion (CSV/Excel/API)
- [ ] Column auto-detection
- [ ] Exact matching (Phase 1)

### Phase 2: Matching
- [ ] Fuzzy matching (Phase 2: amount + date + vendor)
- [ ] Partial payment handling (Phase 3)
- [ ] Combination matching (Phase 4)
- [ ] Rule-based matching (Phase 5)

### Phase 3: Polish
- [ ] Exception reporting with suggested matches
- [ ] COA mapping UI
- [ ] Reconciliation report generation
- [ ] Evidence export (JSON/ZIP)

### Phase 4: Launch
- [ ] MCP server + skills
- [ ] Web UI (React + Tailwind)
- [ ] README + documentation
- [ ] Demo video
- [ ] Blog post
- [ ] Publish to GitHub + npm

## Success Metrics
- 500 GitHub stars in first month
- 50 active users (accountants using it weekly)
- 5 blog posts / demo videos / community mentions

## What We're NOT Building
- No accounting (use QBO/Xero for that)
- No payment processing (use existing bank rails)
- No ERP integration (that's yoraito-erp's job)
- No AI that calculates matches (AI suggests, code executes)
- No real-time collaboration (single-user first, multi-tenant in v2)
- No mobile app (responsive web first)
- No e-signing (use existing e-sign tools)
