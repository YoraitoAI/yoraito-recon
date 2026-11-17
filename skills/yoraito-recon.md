---
name: yoraito-recon
description: Reconcile transactions across GL, bank, subledger, and any number of sources. Fuzzy matching, partial payments, N-way reconciliation, exception reporting with AI explanations. Use when matching transactions, finding unmatched items, or generating reconciliation reports.
---

# yoraito-recon Skill

## When to Use

- User wants to reconcile bank statement to GL
- User has multiple data sources to match (GL, bank, subledger, processor)
- User needs to find unmatched transactions
- User wants exception reporting with suggested matches
- User needs evidence packs for audit

## Available MCP Tools

All tools return JSON (or text). User errors come back as `{"error": "..."}` rather than raising.

### recon_ingest
Import a source file (CSV, Excel .xlsx, text-based PDF). Returns the column mapping used and data-quality warnings —
**check the mapping and warnings** before matching.

```
recon_ingest(file_path="gl.csv", source_type="gl", source_name="General Ledger")
```

### recon_match
Run the matching engine across **all** ingested sources (needs at least 2). Replaces earlier results; exceptions the
user already resolved/dismissed keep their state.

```
recon_match(amount_tolerance=0.01, date_tolerance=3, vendor_threshold=0.8, ignore_sign=False, engine="rules", min_probability=0.7)
```

### recon_exceptions
List exceptions with transaction details, a classified type (`unmatched`, `date_mismatch`, `amount_mismatch`,
`vendor_mismatch`), and the closest near-miss.

```
recon_exceptions(status="open")
```

### recon_resolve_exception  (WRITES)
Mark an exception `resolved`, `dismissed` or `open`, with a note. Only call this after the user has decided.

```
recon_resolve_exception(exception_id="exc_txn_src_gl_ab12cd34_5", status="dismissed", resolution="timing difference")
```

### recon_summary
Sources, counts, match rate, open exceptions, and whether results are stale (sources changed since the last run).

`recon_ingest` handles messy files (preamble above the table, Withdrawal/Deposit columns, footers); check the returned
`columns` and `warnings`. After `recon_match`, `recon_match`/`recon_summary` list the available **totals** links and `recon_totals` returns their rows (aggregate comparisons by reference
and settlement date, e.g. payments per booking, or processor batches against bank credits) - use them when one-to-one matching looks poor.

### recon_report
Plain-text reconciliation report.

### recon_export_excel  (WRITES a file)
Write the Excel reconciliation workbook (Summary, Matches, Exceptions, one sheet per source) to `out_path`.
Pass `history_id` to export a saved run. Only call it when the user asked for the Excel output.

`engine="probabilistic"` adds a Splink pass for what the rules left unmatched (needs the optional dependency; if it cannot run,
`summary.notes` says why and the rules result is used). Probabilistic matches carry `criteria.evidence` (per-field match weights).

### recon_find_duplicates
Items that look entered twice within one source (same amount, close dates, same vendor/reference, typos tolerated). No AI needed.

### recon_history
Saved reconciliations (every `recon_match` run is recorded): name, date, files, match rate, open items.

### recon_explain_exception
Plain-English explanation of an exception (AI if configured, otherwise a basic note).

```
recon_explain_exception(exception_id="exc_txn_src_gl_ab12cd34_5")
```

### AI helpers (return `[]`/null unless an AI provider is configured)
- `recon_suggest_columns(file_path)` — AI-assisted column detection for unknown formats
- `recon_suggest_matches(exception_id)` — likely matches for an exception
- `recon_detect_anomalies()` — duplicates, outliers, round numbers
- `recon_generate_rules()` — propose matching rules from matched groups

## Workflow

1. **Ingest**: `recon_ingest` for each source (GL, bank, subledger, …) — review the column mapping and warnings
2. **Match**: `recon_match`
3. **Review**: `recon_exceptions(status="open")`
4. **Explain**: `recon_explain_exception` for any exception the user asks about
5. **Decide**: `recon_resolve_exception` once the user has decided
6. **Report**: `recon_report`, or CLI `yoraito-recon report` / `yoraito-recon evidence`

## CLI Usage

```bash
yoraito-recon ingest gl.csv --type gl --source-name "General Ledger"
yoraito-recon ingest bank.csv --type bank --source-name "Bank Statement"
yoraito-recon detect-columns gl.csv
yoraito-recon match
yoraito-recon exceptions --status open
yoraito-recon resolve <exception_id> --status resolved --note "paid by cheque"
yoraito-recon explain <exception_id>
yoraito-recon excel --out reconciliation.xlsx
yoraito-recon history
yoraito-recon report --out report.txt
yoraito-recon evidence --out evidence
yoraito-recon web            # http://localhost:17843
```

## AI Boundary

- AI suggests, code executes. AI never calculates match confidence or makes match decisions.
- No AI-generated numbers. Every number comes from code.
- Writes (`recon_resolve_exception`) need the user's decision first.
- Resolutions record who made them and when (`resolved_by`, `resolved_at`).
