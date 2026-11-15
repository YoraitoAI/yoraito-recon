# yoraito-recon — Open-Source Account Reconciliation Engine

Like BlackLine but free. Match transactions across GL, bank, subledger, and any number of sources. Fuzzy matching, partial payments, N-way reconciliation, AI-assisted. Local-first, no cloud.

## Quick Start

```bash
# Install
pip install yoraito-recon

# Ingest sources (CSV, Excel, or PDF)
yoraito-recon ingest gl.csv --type gl --source-name "General Ledger"
yoraito-recon ingest bank.csv --type bank --source-name "Bank Statement"
yoraito-recon ingest subledger.csv --type subledger --source-name "AR Subledger"

# Auto-detect columns
yoraito-recon detect-columns gl.csv

# Run N-way matching
yoraito-recon match

# View exceptions
yoraito-recon exceptions

# AI explain an exception
yoraito-recon explain <exception_id>

# AI detect anomalies
yoraito-recon anomalies

# AI suggest column mapping
yoraito-recon suggest-columns unknown_format.csv

# Generate report
yoraito-recon report --out report.txt

# Export evidence pack (JSON + ZIP)
yoraito-recon evidence --out evidence

# Web app
yoraito-recon-web  # opens browser at localhost:17843
```

## Features

- **N-way matching** — 2-way, 3-way, 4-way, or any number of sources
- **Exact matching** — shared reference/invoice number (100% confidence)
- **Fuzzy matching** — amount + date + vendor with configurable tolerance
- **Partial payments** — one payment → multiple invoices (or vice versa)
- **Column auto-detection** — automatically maps CSV/Excel/PDF columns
- **PDF support** — pdfplumber for table extraction, pytesseract for OCR (scanned PDFs)
- **Debit/credit support** — handles separate debit/credit columns
- **Exception reporting** — unmatched items with suggested matches and confidence scores
- **AI-assisted column detection** — AI suggests column mapping for unknown formats
- **AI match suggestions** — AI suggests likely matches for exceptions
- **AI exception explanations** — AI explains why something didn't match
- **AI anomaly detection** — AI flags duplicates, unusual patterns
- **AI rule generation** — AI proposes matching rules from observed patterns
- **Evidence export** — JSON + ZIP evidence packs with integrity hashes
- **Reconciliation report** — text report with sources, summary, matches, exceptions
- **DuckDB storage** — local, no database setup
- **Web UI** — upload files, see matches and exceptions
- **MCP server** — 9 tools for AI agents
- **CLI** — full command-line interface
- **100% local** — no cloud, no data leaves your machine

## AI Integration

Works with any OpenAI-compatible endpoint (Ollama, OpenAI, Anthropic, etc.):
```bash
export YORAITO_AI_PROVIDER=ollama  # or openai, anthropic, auto
export YORAITO_AI_MODEL=llama3.2   # or gpt-4o, claude-sonnet-4-20250514
export YORAITO_AI_BASE_URL=http://localhost:11434/v1  # for Ollama
```

AI proposes, code executes. AI never calculates match confidence or makes match decisions.

## Architecture

- **Backend**: Python (FastAPI)
- **Matching**: Custom Python (fuzzy matching, Levenshtein, partial payments, N-way)
- **PDF**: pdfplumber (table extraction) + pytesseract (OCR for scanned statements)
- **Database**: DuckDB (local, on Parquet files)
- **Frontend**: Single-page HTML/JS (no build step)
- **MCP Server**: Python (mcp library), stdio transport
- **AI**: OpenAI-compatible endpoints (column suggestions, match suggestions, exception explanations, anomaly detection, rule generation)

## Development

```bash
pip install -e ".[dev]"
pytest  # 20+ tests
```

## License

MIT License.
