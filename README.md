<p align="center"><img src="src/yoraito_recon/web/static/brand/recon-lockup-light.svg" alt="Yoraito Recon" width="360"></p>

# yoraito-recon — Open-Source Account Reconciliation Engine

**Status: alpha.** Check every match and exception against the source files before relying on the reconciliation.

Match transactions across GL, bank, subledger and any number of other sources. Exact, fuzzy and partial-payment
matching, N-way reconciliation, an exceptions workflow, and optional AI explanations. Local-first: your data stays in
one DuckDB file on your machine.

## Run it locally (Windows)

```powershell
.\run-local.ps1            # creates .venv, installs, starts the web app and opens http://localhost:17843
```

The app has two pages in its sidebar:

- **Reconcile** — add files, choose the matching rules, run, review the results, and download the Excel reconciliation sheet.
- **History** — every run is saved automatically (files used, settings, results). Open one to review it again or re-download its Excel sheet.

Try it with the files in [samples/scenarios/](samples/scenarios/README.md) (one folder per match type, with the expected
results). Data lives in `.local-data/recon.duckdb` (git-ignored); delete that folder to start over.

### Optional: probabilistic matching (Splink)

```bash
pip install -e ".[probabilistic]"      # then pick "Rules + Probabilistic (Splink)" under Matching engine
```

See [Probabilistic matching](#probabilistic-matching-splink) below for what it does and when it helps.

### Manual install (any OS)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev]"                                 # add ,ai for the OpenAI/Anthropic SDKs
yoraito-recon web                                       # or: yoraito-recon-web
```

Requires Python 3.11+.

## What it does

1. **Ingest** CSV, Excel (`.xlsx` or legacy `.xls`) or text-based PDF tables — including messy exports (see *Real-world files* below). Columns are auto-detected (exact header names win over loose
   matches); dates in common formats (`2026-10-01`, `10/01/2026`, `15-Jan-2026`, Excel serials…) are normalised to ISO;
   `(1,234.50)`, `1.234,56`, `$` and trailing-minus amounts are understood; title rows above an Excel table and repeated
   header/`Total` rows are skipped. Each file produces data-quality warnings (e.g. unreadable amounts).
2. **Match** across all sources (2-way, 3-way, N-way), in passes over whatever is still unmatched:
   - *Exact* — same reference, amount within tolerance, date within tolerance
   - *Fuzzy* — amount + date within tolerance + similar vendor/description; pairs are ranked best-first, so results don't depend on row order
   - *Partial* — one item equals the sum of several in another source (either direction)
   - *Probabilistic* (optional) — a [Splink](https://github.com/moj-analytical-services/splink) model scores what the rules left unmatched
   - *Combination* — several items equal the sum of several (many-to-many), only between items with a similar name and close dates

   Options: amount / date / name-similarity tolerances (with Strict / Normal / Loose presets) and *Ignore +/− sign*
   (for when a ledger credit is the bank's debit).
3. **Review exceptions** — each unmatched item is classified (`unmatched`, `date_mismatch`, `amount_mismatch`,
   `vendor_mismatch`) with the closest near-miss. Resolve / dismiss / reopen with a note; your decisions survive re-runs.
4. **Export** an Excel reconciliation workbook where each sheet answers one question: *Summary* (did it reconcile, what each comparison found, control totals
   with money in and out split), *To review* (the short action list), *Full matches* (one-to-one), *Partial matches* (one-to-many / many-to-many, with a
   **Check** flag for groups that agree on amounts and dates only), one *Totals* sheet per aggregate comparison, and one sheet per file with every row's
   status (matched, explained by a total, out of scope, to review). Also a text report and an evidence pack (ZIP with JSON, report and a SHA-256).
5. **History** — each run is recorded with its files and settings; a re-run with the same files and settings updates the entry.

### Command line

```bash
yoraito-recon ingest samples/gl.csv --type gl --source-name "General Ledger"
yoraito-recon ingest samples/bank.csv --type bank --source-name "Bank"
yoraito-recon match                       # --amount-tolerance 0.01 --date-tolerance 3 --vendor-threshold 0.8 [--ignore-sign] [--name NAME]
yoraito-recon exceptions --status open
yoraito-recon resolve <exception_id> --status dismissed --note "timing difference"
yoraito-recon excel --out reconciliation.xlsx   # --history-id ID for a saved run
yoraito-recon history                     # list saved runs (--delete ID to remove one)
yoraito-recon duplicates                  # items entered twice within a file
yoraito-recon match --engine probabilistic   # add the Splink pass (--min-probability 0.7)
yoraito-recon report --out report.txt
yoraito-recon evidence --out evidence     # writes evidence.json + evidence.zip
yoraito-recon sources | summary | detect-columns FILE | coa-suggest A.csv B.csv | reset --yes
yoraito-recon dashboard                   # KPIs, ageing, coverage per file
yoraito-recon checks                      # reliability checks; exit code 2 when the sign-off gate is closed
yoraito-recon signoff submit --by "Asha"  # also: approve | reject | reopen (--comment ...), or no action for the status
yoraito-recon audit                       # who did what, newest first
yoraito-recon queries                     # clarification requests for the open items, one message per file
```
Every data command accepts `--db PATH`. Default database: `$YORAITO_DB_PATH`, else `~/.yoraito-recon/data.duckdb`.

### MCP server (for AI agents)

`yoraito-recon-mcp` speaks MCP over stdio. Tools: `recon_ingest`, `recon_match`, `recon_exceptions`, `recon_summary`,
`recon_resolve_exception`, `recon_report`, `recon_history`, `recon_export_excel`, `recon_find_duplicates`, and the AI helpers `recon_suggest_columns`, `recon_suggest_matches`,
`recon_explain_exception`, `recon_detect_anomalies`, `recon_generate_rules`, and the review tools `recon_checks`, `recon_dashboard`,
`recon_queries`, `recon_signoff_status`, `recon_submit_for_review`. Agents can read everything and submit a reconciliation for review,
but **cannot approve or reject it**: that is a human decision. Example client config:

```json
{ "mcpServers": { "yoraito-recon": { "command": "yoraito-recon-mcp" } } }
```

## Dashboard, checks, sign-off and audit trail

- **Dashboard** (sidebar): reconciled rate, open items and their value, the trend across saved runs, open items by age, coverage per file,
  what kind of problem the open items are, recent runs with their sign-off status, and recent activity.
- **Checks** tab: deterministic checks on the finished result (never AI): results still match the files, every matched group balances, the files
  cover overlapping dates, share of items still open (<10% pass, 10-30% warn, >30% fail), low-confidence matches, material open items,
  ageing, per-file coverage, plus the running-balance and duplicate checks. Each shows its evidence. A **critical** failure closes the sign-off gate.
- **Sign-off** tab: submit, approve, reject or reopen a saved run, each with your name and a comment where it matters (rejecting, reopening, or
  approving while items are open). Approval is **blocked while a critical check fails**, is **reset automatically** if the results change or an item is
  resolved afterwards, and the page says if the same person prepared and approved it. The full **audit trail** (runs, resolve/dismiss/reopen, comments,
  every sign-off step) is below. It is a local tool with no accounts: the name is whatever you type, and is remembered only in your browser.
- **Queries** tab: every open item turned into a question for the owner of its file, ranked by amount and age, with a ready-to-send message per file
  (copy, or open in your email app). Optional AI polish keeps the wording tidy and is discarded if it changes any amount.
- **Comments** on each item in *Needs review* (append-only threads).
- The audit trail, checks and sign-off are included in the evidence pack (`evidence.json` -> `review`).

## Real-world files

Bank statements and processor reports are rarely clean tables. Ingest copes with:

- **Account details above the table** (30+ lines on a bank statement): the header row is found by an ensemble of detectors
  (content scoring with accounting/banking vocabulary, DuckDB's CSV reader, Excel structure such as merged banners and
  frozen panes, and a "does this row name a date and an amount?" check). Adapted from the `endgame` repo's header detector.
- **Separate Withdrawal / Deposit (or Debit / Credit) columns.** Bank and processor files: deposits positive; ledgers: debits positive.
- **Footer lines** ("Opening Balance: …") are skipped; duplicate or blank header names are made unique.
- **Several candidate columns**: `booking_date` beats `data_entry_date`; `Deal ID` beats `Payment ID` as the reference;
  `Net Amount` is the amount and `Gross Amount` / `Settlement Date` are kept for aggregate matching.
- **A live preview before you upload**: the UI shows the header line it found, row count, date range and sample rows, and lets you change
  any column with a dropdown (the preview updates immediately). The same view from the terminal: `yoraito-recon preview FILE --type bank`.

## Totals: aggregate reconciliation

One-to-one matching cannot reconcile *batches* and *instalments*. After a run, the **Totals** tab (and Excel sheets) compare **sums**.
Nothing is keyed on header names — links are **discovered from the values**, so a renamed column does not break them:

- **By reference** — items grouped by the ID two files share (the column is found by overlapping values, e.g. `Deal ID` ↔ `deal_id`, whatever
  it is called) and added up: "booked 150,000, paid 50,000 → 100,000 outstanding", "paid 65,000 on a 60,000 booking → overpaid".
- **By batch** — every plausible grouping column of a file (a settlement date, a payout id …) is tried, and the one whose group totals actually appear
  as credits in the other file is used: "143 payments settled on 6 April = one bank credit of 8,097,173.25". A credit covering several consecutive
  batches (a weekend) is recognised; a short settlement shows as a near miss.
- **Outstanding balances paid directly** — what a booking still owes after the processor's payments is matched to the bank credits no batch explains.
  Same amount alone proves nothing (round amounts recur), so the **name** must support it; the pairs are scored by **Splink**, which learns how much a shared
  name is worth (shared name words when the files are small).

Totals within **Totals tolerance (%)** (default 0.1) are *close*, not a mismatch — set 2–3 to absorb gateway fees. A settlement paid out as 2–3 separate
credits is matched. Anything a totals row explains is **not** listed as a transaction exception, and rows of a direction no other file contains (bank
withdrawals when the other files only have receipts) are **out of scope** instead of failures.

Links appear only when the data supports them (some IDs must carry several items; batch totals must actually appear as credits), so ordinary one-to-one files
are unaffected.
[samples/scenarios/8-razorpay-three-way](samples/scenarios/8-razorpay-three-way/README.md) walks through bookings + Razorpay + bank.

## How the engine decides a match (evidence rules)

Every item ends in one of three places: **matched** (one-to-one, or part of a composite: the instalments of a deal, a
settlement batch, a balance paid in chunks), **matched but its group differs** (outstanding or overpaid deal, short
settlement - listed on *Differences*), or **no counterpart anywhere** (the only thing on *To review*).

- **An ID, a settlement batch or a name must support every many-to-one match.** Amounts adding up alone are not evidence:
  with many round amounts, almost any number can be built from some combination.
- **Automatic coincidence check.** Each run repeats the amount-only partial search with the other files' dates scrambled by
  weeks. If chance alone produces a comparable number of "matches", the amount-only matches are dropped and a note says why.
  (On a synthetic bookings/Razorpay/bank set: 102 amount-only matches, about 95 with scrambled dates, so all were dropped;
  ID-supported matches vanished when dates were scrambled, so they are real.)
- **Net or gross.** A booking is compared with the processor's payments on whichever basis agrees: net (after fees) or gross
  (what the customer paid). The basis is shown per row.
- **Direct payments by name.** What a booking still owes after the processor is matched to unexplained bank credits whose
  name supports it: one credit (scored by Splink), several credits adding up to it (chunks), or a part payment. Names are
  compared with RapidFuzz (spelling variants count) and weighted by how rare each word is.
- **Hints, not matches** for "same customer name under a different ID" and "credit from the settlement payer outside this file's period".
- **Input checks.** A running-balance tie-out for bank statements and a duplicate-row check for every file appear on the Summary.

## Probabilistic matching (Splink)

Splink is used in two places: (1) an optional **last pass** of transaction matching (below), and (2) the **Totals** step that pairs outstanding balances with
direct bank payments. The web UI selects it by default when it is installed.

The rules engine scores a candidate pair with fixed weights (amount, date, vendor). [Splink](https://github.com/moj-analytical-services/splink)
(MIT, from the UK Ministry of Justice, runs on DuckDB like this app) implements the Fellegi–Sunter record-linkage model instead:
it **learns from your own data** how much each kind of evidence is worth — a reference one typo apart, a date one day off, shared words in
the description, agreeing on a rare vendor versus a very common one — and returns a **match probability** per pair, with the
per-field evidence behind it (shown under the *Probabilistic* badge and in the Excel *Evidence* column).

How it is used here:

1. **Last pass, never a replacement.** Every rule-based pass (exact, fuzzy, partial, combination) runs first. The Splink pass only looks at what is *still unmatched*, learning from
   everything not already matched exactly, and links pairs whose probability is at least the threshold (default 0.7). It never overrides a rule
   match. Amount and date tolerances stay hard limits, and a pair is accepted only if the vendor name, reference or description words also support it —
   same amount and a nearby date alone are not evidence (round amounts like 50,000 recur between unrelated parties; on one real bank/Razorpay file this rule
   rejected ~190 look-alike pairs, so Splink correctly added nothing).
2. **Partial / combination matching are unchanged** — they are arithmetic (subset sums), not similarity.
3. **Safe fallback.** If Splink isn't installed, a file has fewer than 25 rows, or training fails, the reconciliation still completes with the rules
   result and a note says why.
4. **Duplicate finder** (*Insights* tab, `yoraito-recon duplicates`): items that look entered twice within one file, typos tolerated. Uses Splink when
   available, otherwise a rule.

Measured on synthetic GL/bank data with known true matches (`python benchmarks/probabilistic_benchmark.py`, seeded, reproducible):

| Scenario | Rules F1 | Rules + Splink F1 | Precision |
|---|---|---|---|
| 60 rows, default noise | 0.943 | **0.972** | 1.000 |
| 200 rows, default noise | 0.936 | **0.963** | 1.000 |
| 1,000 rows, default noise | 0.958 | **0.965** | 0.999 |
| 1,000 rows, no references, noisy names | 0.916 | **0.941** | 0.993 |
| 1,000 rows, extreme noise | 0.913 | 0.913 | 0.988 |

Honest summary: the rules are already strong on this kind of data; Splink adds **0–3 F1 points** (more when references are missing or vendor
names are noisy) at the cost of a few seconds per pair of files, and it never made results worse. Splink *alone* (without the rules) was worse
than the rules on 1,000 rows, which is why it is a second pass. It cannot help when the information simply isn't there, and its unsupervised
training needs a reasonable amount of data. Treat probabilistic matches as "very likely" — review them like any other match.

## Optional AI

AI is **off by default** and never decides matches or scores — code does; AI only explains and suggests.
In the web or desktop app, open **AI settings** in the sidebar (or click the **AI** badge) to choose a provider:
local **Ollama**, **OpenAI / OpenAI-compatible** (set the base URL for vLLM, LM Studio or a local server),
**Anthropic** or **OpenRouter**, with a model and API key (OpenRouter needs a model name). The settings are saved in `ai-settings.json` next to the
Recon database on this computer; the API key is stored write-only and is never shown again. No extra SDK packages
are needed — calls use plain HTTP. AI stays off until you choose a provider.

For the CLI and MCP server, you can instead set environment variables (only `YORAITO_AI_*` is read, so a stray
`OPENAI_API_KEY` cannot leak data):

```bash
export YORAITO_AI_PROVIDER=ollama           # or openai, anthropic, openrouter
export YORAITO_AI_MODEL=llama3.2            # optional
export YORAITO_AI_BASE_URL=http://localhost:11434/v1   # optional, for Ollama / OpenAI-compatible servers
export YORAITO_AI_API_KEY=...               # not needed for Ollama
```

Transaction data in the prompts is sent to whichever provider you configure. With Ollama on this computer, it
stays on this computer.

### AI assistant (chat), and one shared key for everyone

Switch on **AI assistant** in the sidebar and a small chat button appears at the bottom right. Ask it to summarize the
current reconciliation, explain the open items, how the app works, or answer any accounting / finance question. It only talks —
matching is still done by code. It answers from a summary of your results, from the project's own help text, and from read-only lookups
in your data (open items, transactions, matches, checks, saved runs); every answer says what it was based on. Each message sends the question
plus those pieces to the provider, never the raw files. **How it works, step by step: [docs/AI_CHATBOT.md](docs/AI_CHATBOT.md).**
Score it with `python -m yoraito_recon.chat_eval`.

**When several people use one installation, set the key once on the server.** Start the app with
[OpenRouter](https://openrouter.ai)'s `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` set. Users just flip the switch and chat; they never
see or type a key (it is never sent to the browser, and the *AI settings* screen is hidden and refused). You pay for their usage,
and they can only choose the model, from an allow-list. On Windows, `run-local.ps1` loads a git-ignored `.env` file next to it:

```
OPENROUTER_API_KEY=sk-or-...
OPENROUTER_MODEL=your-model-id                       # required: the model the assistant uses
OPENROUTER_MODELS=model-one,model-two                # optional: other models users may pick
YORAITO_AI_RATE_LIMIT=30                             # optional: chat requests per minute for the whole server
```

## Architecture

One Python package, three interfaces (CLI, web, MCP) over one shared core:

| Module | Role |
|---|---|
| `parser.py` | CSV/Excel/PDF → normalised `Transaction`s (messy-file aware, with a preview) |
| `header_detector.py` | finds the real header row under preambles (adapted from the `endgame` repo) |
| `totals.py` | aggregate reconciliation: totals by reference and by settlement date |
| `matching.py` | exact → fuzzy → partial N-way engine, exception classification |
| `workflow.py` | ingest / run / results / history / resolve / explain — used by CLI, web and MCP |
| `storage.py` | DuckDB persistence (single local file) |
| `evidence.py` | text report and evidence pack |
| `export.py` | Excel reconciliation workbook (live results or a history snapshot) |
| `coa.py` | chart-of-accounts mapping suggestions |
| `probabilistic.py` | optional Splink pass and duplicate finder |
| `ai.py`, `llm.py` | optional LLM helpers and provider selection |
| `web/` | FastAPI app + single-file UI (no build step) |

## Limitations

- Scanned/image-only PDFs are not supported (no OCR).
- Amounts are stored as floating point and compared with a tolerance.
- Signs must agree unless you tick *Ignore the +/− sign*; with it on, a refund can pair with an invoice of the same size.
- Currencies are not converted or compared; reconcile one currency at a time.
- Many-to-many matching looks at 2–3 items per side and only between similar names; larger groupings stay as exceptions.
- Each history entry stores a full snapshot of the results, so very large reconciliations make the database file larger.
- One writer at a time: don't run the web app and the MCP server against the same database file simultaneously.
- The web app has no login; it binds to `127.0.0.1` and rejects non-local `Host` headers. Don't expose it to a network.

## Development

```bash
pip install -e ".[dev]"
pytest          # tests use a throwaway database; they never touch ~/.yoraito-recon
```

## MCP server in the desktop install

The Windows installer also ships `yoraito-recon-mcp.exe` at
`%LOCALAPPDATA%\Programs\Yoraito Recon\resources\mcp\yoraito-recon-mcp.exe`. The release page carries the same
binary and its SHA-256. Add it as a local stdio MCP server.

It reads and writes the same `~/.yoraito-recon` data as the app. The Claude suite serves the
same tools through `yoraito-mcp`; this standalone binary is for YoraitoWork, Cursor and other
MCP clients.

## License

MIT License.

## Yoraito Core

Pin `7f1ef75`. Replace `evidence.py` with `yoraito_core.evidence` and `yoraito_core.close_package`. Replace `matching.py` with `yoraito_core.matching` and `matching_fields`. Replace `mcp_server.py` with `yoraito_core.mcp.server.register_registry`. Keep the bank and Tally layouts and the storage tables. See `yoraito-core/docs/ADOPTION.md` and `docs/GENERICITY.md`.
