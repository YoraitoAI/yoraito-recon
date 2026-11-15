# yoraito-recon — Open-Source Account Reconciliation Engine

Match transactions across GL, bank, subledger and any number of other sources. Exact, fuzzy and partial-payment
matching, N-way reconciliation, an exceptions workflow, and optional AI explanations. Local-first: your data stays in
one DuckDB file on your machine.

## Run it locally (Windows)

```powershell
.\run-local.ps1            # creates .venv, installs, starts the web app and opens http://localhost:17843
```

Then upload `samples/gl.csv` (type *General Ledger*) and `samples/bank.csv` (type *Bank Statement*) and click
**Run matching**. [samples/README.md](samples/README.md) explains what each sample row demonstrates.
Data lives in `.local-data/recon.duckdb` (git-ignored); use the **Reset all data** button or delete that folder to start over.

### Manual install (any OS)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"                                 # add ,ai for the OpenAI/Anthropic SDKs
yoraito-recon web                                       # or: yoraito-recon-web
```

Requires Python 3.11+.

## What it does

1. **Ingest** CSV, Excel (`.xlsx`) or text-based PDF tables. Columns are auto-detected (exact header names win over loose
   matches); dates in common formats (`2026-10-01`, `10/01/2026`, `15-Jan-2026`, Excel serials…) are normalised to ISO;
   `(1,234.50)`, `1.234,56`, `$` and trailing-minus amounts are understood; title rows above an Excel table and repeated
   header/`Total` rows are skipped. Each file produces data-quality warnings (e.g. unreadable amounts).
2. **Match** across all sources, in three passes over whatever is still unmatched:
   - *Exact* — same reference, amount within tolerance, date within tolerance
   - *Fuzzy* — amount + date within tolerance + similar vendor/description
   - *Partial* — one item equals the sum of several in another source (either direction)
3. **Review exceptions** — each unmatched item is classified (`unmatched`, `date_mismatch`, `amount_mismatch`,
   `vendor_mismatch`) with the closest near-miss. Resolve / dismiss / reopen with a note; your decisions survive re-runs.
4. **Export** a text report and an evidence pack (ZIP with JSON, report and a SHA-256 of the transactions).

### Command line

```bash
yoraito-recon ingest samples/gl.csv --type gl --source-name "General Ledger"
yoraito-recon ingest samples/bank.csv --type bank --source-name "Bank"
yoraito-recon match                       # --amount-tolerance 0.01 --date-tolerance 3 --vendor-threshold 0.8
yoraito-recon exceptions --status open
yoraito-recon resolve <exception_id> --status dismissed --note "timing difference"
yoraito-recon report --out report.txt
yoraito-recon evidence --out evidence     # writes evidence.json + evidence.zip
yoraito-recon sources | summary | detect-columns FILE | coa-suggest A.csv B.csv | reset --yes
```
Every data command accepts `--db PATH`. Default database: `$YORAITO_DB_PATH`, else `~/.yoraito-recon/data.duckdb`.

### MCP server (for AI agents)

`yoraito-recon-mcp` speaks MCP over stdio. Tools: `recon_ingest`, `recon_match`, `recon_exceptions`, `recon_summary`,
`recon_resolve_exception`, `recon_report`, and the AI helpers `recon_suggest_columns`, `recon_suggest_matches`,
`recon_explain_exception`, `recon_detect_anomalies`, `recon_generate_rules`. Example client config:

```json
{ "mcpServers": { "yoraito-recon": { "command": "yoraito-recon-mcp" } } }
```

## Optional AI

AI is **off by default** and never decides matches or scores — code does; AI only explains and suggests.
Enable it by setting variables *before* starting the app (only `YORAITO_AI_*` is read, so a stray `OPENAI_API_KEY` can't leak data):

```bash
pip install -e ".[ai]"
export YORAITO_AI_PROVIDER=ollama           # or openai, anthropic
export YORAITO_AI_MODEL=llama3.2            # optional
export YORAITO_AI_BASE_URL=http://localhost:11434/v1   # optional, for Ollama / OpenAI-compatible servers
export YORAITO_AI_API_KEY=...               # not needed for Ollama
```
Transaction data in the prompts is sent to whichever provider you configure.

## Architecture

One Python package, three interfaces (CLI, web, MCP) over one shared core:

| Module | Role |
|---|---|
| `parser.py` | CSV/Excel/PDF → normalised `Transaction`s |
| `matching.py` | exact → fuzzy → partial N-way engine, exception classification |
| `workflow.py` | ingest / run / results / resolve / explain — used by CLI, web and MCP |
| `storage.py` | DuckDB persistence (single local file) |
| `evidence.py` | text report and evidence pack |
| `coa.py` | chart-of-accounts mapping suggestions |
| `ai.py`, `llm.py` | optional LLM helpers and provider selection |
| `web/` | FastAPI app + single-file UI (no build step) |

## Limitations

- Scanned/image-only PDFs are not supported (no OCR).
- Amounts are stored as floating point and compared with a tolerance.
- Sign conventions are not reconciled across sources (a GL debit vs. a bank credit of the same size won't match).
- One writer at a time: don't run the web app and the MCP server against the same database file simultaneously.
- The web app has no login; it binds to `127.0.0.1` and rejects non-local `Host` headers. Don't expose it to a network.

## Development

```bash
pip install -e ".[dev]"
pytest          # tests use a throwaway database; they never touch ~/.yoraito-recon
```

## License

MIT License.
