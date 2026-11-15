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

### recon_ingest
Import a source file (CSV, Excel, PDF).

```
recon_ingest(file_path="gl.csv", source_type="gl", source_name="General Ledger")
```

### recon_match
Run the matching engine across all ingested sources.

```
recon_match(amount_tolerance=0.01, date_tolerance=3, vendor_threshold=0.8)
```

### recon_exceptions
List reconciliation exceptions.

```
recon_exceptions(status="open")
```

### recon_summary
Get reconciliation summary.

```
recon_summary()
```

### recon_suggest_columns
AI-assisted column detection for unknown file formats.

```
recon_suggest_columns(file_path="unknown.csv")
```

### recon_explain_exception
AI explains why a transaction didn't match.

```
recon_explain_exception(exception_id="exc_123")
```

### recon_detect_anomalies
AI detects unusual patterns (duplicates, outliers, etc.).

```
recon_detect_anomalies()
```

### recon_generate_rules
AI proposes matching rules from observed patterns.

```
recon_generate_rules()
```

## Workflow

1. **Ingest**: Use `recon_ingest` for each source file (GL, bank, subledger, etc.)
2. **Match**: Use `recon_match` to run the matching engine
3. **Review**: Use `recon_exceptions` to see unmatched items
4. **Explain**: Use `recon_explain_exception` for AI explanations
5. **Anomalies**: Use `recon_detect_anomalies` to flag unusual patterns
6. **Rules**: Use `recon_generate_rules` to propose automation rules
7. **Report**: Use CLI `yoraito-recon report` or `yoraito-recon evidence`

## CLI Usage

```bash
# Ingest sources
yoraito-recon ingest gl.csv --type gl --source-name "General Ledger"
yoraito-recon ingest bank.pdf --type bank --source-name "Bank Statement"

# Auto-detect columns
yoraito-recon detect-columns gl.csv

# AI suggest columns
yoraito-recon suggest-columns unknown.csv

# Run matching
yoraito-recon match

# View exceptions
yoraito-recon exceptions

# AI explain exception
yoraito-recon explain <exception_id>

# AI detect anomalies
yoraito-recon anomalies

# Generate report
yoraito-recon report --out report.txt

# Export evidence pack
yoraito-recon evidence --out evidence

# Web app
yoraito-recon-web  # opens browser at localhost:17843
```

## AI Boundary

- AI suggests, code executes. AI never calculates match confidence or makes match decisions.
- No AI-generated numbers. Every number comes from code.
- Human approval for writes.
- Evidence trail for every AI action.
