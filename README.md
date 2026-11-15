# yoraito-recon — Open-Source Account Reconciliation Engine

Like BlackLine but free. Match transactions across GL, bank, and subledger. Fuzzy matching, partial payments, exception reporting. Local-first, no cloud.

## Quick Start

```bash
# Install
pip install yoraito-recon

# Ingest two sources
yoraito-recon ingest gl.csv --type gl --source-name "General Ledger"
yoraito-recon ingest bank.csv --type bank --source-name "Bank Statement"

# Auto-detect columns
yoraito-recon detect-columns gl.csv

# Run matching
yoraito-recon match

# View exceptions
yoraito-recon exceptions

# Summary
yoraito-recon summary

# Web app
yoraito-recon-web  # opens browser at localhost:17843
```

## Features

- **Exact matching** — shared reference/invoice number (100% confidence)
- **Fuzzy matching** — amount + date + vendor with configurable tolerance
- **Partial payments** — one payment → multiple invoices (or vice versa)
- **Exception reporting** — unmatched items with suggested matches and confidence scores
- **Column auto-detection** — automatically maps CSV/Excel columns
- **DuckDB storage** — local, no database setup
- **Web UI** — upload files, see matches and exceptions
- **MCP server** — expose as AI tools for Claude, Cursor, OpenCode
- **100% local** — no cloud, no data leaves your machine

## AI Integration

Works with any OpenAI-compatible endpoint (Ollama, OpenAI, Anthropic, etc.):
```bash
export YORAITO_AI_PROVIDER=ollama  # or openai, anthropic, auto
export YORAITO_AI_MODEL=llama3.2   # or gpt-4o, claude-sonnet-4-20250514
```

## Architecture

- **Backend**: Python (FastAPI)
- **Matching**: Custom Python (fuzzy matching, Levenshtein, partial payments)
- **Database**: DuckDB (local, on Parquet files)
- **Frontend**: Single-page HTML/JS (no build step)
- **MCP Server**: Python (mcp library), stdio transport

## Development

```bash
pip install -e ".[dev]"
pytest  # 17+ tests
```

## License

MIT License.
