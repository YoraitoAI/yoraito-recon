# Yoraito Recon help

This file is the assistant's project knowledge. The chat finds the sections that match a question and shows them to the model, so answers
about how the app works come from here and not from the model's memory. Keep each section short and self-contained; start it with the words a
user would use when asking. Run `python -m pytest tests/test_chat_rag.py` after editing: it checks that common questions still find the right section.

## What Yoraito Recon does
Yoraito Recon compares two or more lists of transactions (for example a general ledger and a bank statement, or bookings, a payment processor and a bank) and pairs the items that agree. Whatever has no counterpart anywhere is listed under Needs review. Everything runs on this computer; files are stored in a local DuckDB database. The app has four areas: Dashboard, Reconcile, History and (when no server key is set) AI settings.

## How to run a reconciliation, step by step
1. Reconcile page, step 1: add your files (CSV, Excel .xlsx or .xls, or text-based PDF, up to 50 MB each). Each file is a source; choose its type (General Ledger, Bank Statement, Subledger or Payment Processor). The type is only a label. Several monthly files with the same layout can be added as one source.
2. Step 2: set the matching rules (tolerances) and click Run matching. The defaults suit most cases.
3. Step 3: review. Open items are under Needs review with the reason and the closest candidate. Resolve or dismiss each one with a note.
4. Step 4: download the Excel reconciliation sheet. Every run is saved automatically in History.
Use New reconciliation to clear the current files and start again; saved runs stay in History.

## Source types and file formats
Source types are General Ledger (gl), Bank Statement (bank), Subledger (subledger) and Payment Processor (processor). The type is a label only; matching treats all sources equally. Two sources make a 2-way reconciliation, three or more make an N-way one. Files need a date column and an amount column. Account details above the table, footer lines such as Opening Balance, and separate Withdrawal/Deposit or Debit/Credit columns are handled. The preview before upload shows the header row found, the column mapping and sample rows, and lets you change a column.

## Match types: exact, fuzzy, partial, combination, probabilistic
Matching runs in passes over whatever is still unmatched.
- Exact: same reference, amount within tolerance and date within tolerance.
- Fuzzy: same amount and date within tolerance and a similar vendor or description; no reference needed.
- Partial: one item equals the sum of several in another source, for example one payment for three invoices (either direction).
- Combination: several items equal the sum of several others (many-to-many), only between items with a similar name and close dates.
- Probabilistic: optional last pass using Splink; it scores what the rules left over. Treat these as very likely and review them like any match.
Every many-to-one match must be supported by an ID, a settlement batch or a name; amounts adding up alone is not evidence.

## Matching tolerances and presets
Amount tolerance is how far two amounts may differ (default 0.01). Date tolerance is how many days apart the dates may be (default 3). Name similarity (0 to 1, default 0.8) is used for fuzzy matching. Presets: Strict (amount 0, date 0 days, similarity 0.9), Normal (0.01, 3 days, 0.8) and Loose (1.00, 7 days, 0.7). Ignore +/- sign is for when a ledger credit is the bank's debit. Only the dates every file covers can be compared if you choose the period option. Totals tolerance (%) is separate and applies to aggregate comparisons.

## Exceptions and Needs review: the four kinds
An exception is an item with no counterpart that needs a person. Each one is classified:
- No counterpart (unmatched): nothing in any other file relates to it.
- Amount differs (amount_mismatch): a close candidate exists but the amounts are not within tolerance.
- Date too far apart (date_mismatch): same amount but the dates are outside the date tolerance.
- Name differs (vendor_mismatch): amount and date fit but the names are too different.
Each shows the closest near-miss. You can Resolve, Dismiss or Reopen with a note, and add comments; your decisions survive re-runs. A run saved by an older version may be missing some orphans; they are added back so the count and the sheet agree.

## Reconciled rate, with counterpart, fully reconciled, open items
Items with a counterpart are those matched one-to-one, in a composite group (instalments, a settlement batch) or explained by a totals link. Fully reconciled items are matched or belong to at least one link that balances. The reconciled rate on the Dashboard is the share fully reconciled. Open items are the exceptions still open; open value is the sum of their absolute amounts. An item with a counterpart whose group has a difference (outstanding, overpaid, short settlement) is listed under Differences, not as an orphan.

## Totals: batches, instalments and aggregate matching
One-to-one matching cannot reconcile batches and instalments, so after a run the Totals tab compares sums. By reference: items grouped by an ID two files share are added up (booked 150,000, paid 50,000 gives 100,000 outstanding; paid 65,000 on a 60,000 booking is overpaid). By batch: a grouping column such as a settlement date or payout id is found whose totals appear as credits in the other file (143 payments settled on one day equal one bank credit). Outstanding balances paid directly are matched to bank credits by name. Totals within the Totals tolerance (default 0.1 percent) count as close, not a mismatch; use 2 to 3 to absorb gateway fees. Rows of a direction no other file contains, such as bank withdrawals when the other files only have receipts, are out of scope.

## Dashboard
The Dashboard shows: reconciled rate, open items and their value, groups with a difference, reliability checks passed, and sign-off status; the reconciled-rate trend across saved runs (green dot means nothing open, amber means items still open); open items by age (0-30, 31-60, 61-90 and 90+ days, measured on the day of the run); coverage per file; what kind of problem the open items are; recent runs with their sign-off status; and recent activity. Materiality is the amount above which an open item is treated as material.

## Reliability checks and the sign-off gate
Checks run on the finished result and never use AI: results still match the files (freshness), every matched group balances, the files cover overlapping dates, share of items still open (under 10 percent passes, 10 to 30 warns, over 30 fails), low-confidence matches, material open items, ageing, per-file coverage, plus the running-balance and duplicate-row input checks. Each check shows its evidence. A critical failure closes the sign-off gate, which blocks approval. The Checks tab lists them.

## Sign-off, approval and the audit trail
Each saved run can be submitted for review, then approved or rejected, and reopened. Names and comments are recorded; a comment is required when rejecting, reopening, or approving while items are open. Approval is blocked while a critical check fails. Approval resets automatically if the results change or an item is resolved afterwards. The page warns when the same person prepared and approved. The audit trail is append-only and records runs, resolve/dismiss/reopen decisions, comments and every sign-off step. It is a local tool with no accounts: the name is whatever you type, remembered only in your browser. Agents (MCP) may submit for review but cannot approve or reject.

## Queries: clarification requests for open items
The Queries tab turns every open item into a question for the owner of its file, ranked by amount and age, with a ready-to-send message per file that you can copy or open in your email app. Optional AI polish tidies the wording and is discarded if it changes any amount.

## History and saved runs
Every run is saved automatically with its files, settings and results; running again with the same files and settings updates the entry instead of adding a new one. Open an entry to review it read-only, rename it, delete it, or download its Excel sheet again. Delete all history removes every saved run; the current files and results are not affected. Reset all data clears the working data.

## Excel export, report and evidence pack
Download Excel gives a workbook where each sheet answers one question: Summary (did it reconcile, what each comparison found, control totals), To review (the short action list), Full matches, Partial matches (with a Check flag for groups that agree on amounts and dates only), one Totals sheet per aggregate comparison, and one sheet per file with every row's status. There is also a text report and an evidence pack (ZIP with JSON, the report and a SHA-256) that includes checks, sign-off and the audit trail.

## Duplicates and anomalies
Possible double-entered items within a source are found without AI (Duplicates). Anomaly detection (outliers, round-number transactions, missing references) needs an AI provider. Explain asks the AI why one item did not match; it never changes a match.

## AI in this app: what it does and does not do
AI is off by default and never decides matches or scores; code does. AI only explains, suggests, polishes wording and powers the chat assistant. The assistant can read your results (summary, open items, matches, checks, saved runs) and the help text, but it cannot change anything. When AI is on, your questions and the pieces of your results needed to answer are sent to the AI provider; raw files are not. With Ollama on this computer nothing leaves it.

## Setting up the AI provider and the chat assistant
If the administrator started the app with OPENROUTER_API_KEY set, AI is managed by the server: switch on AI assistant in the sidebar and chat; nobody types a key, and users can only choose a model from the allowed list. Otherwise open AI settings in the sidebar (or click the AI badge) and choose Ollama (local), OpenAI or OpenAI-compatible, Anthropic or OpenRouter, with an optional model and API key; the key is stored only on this computer and is never shown again. The chat button at the bottom right opens the assistant.

## Data, privacy and where things are stored
Files stay on this computer. The database is a DuckDB file (.local-data/recon.duckdb when started with run-local.ps1, otherwise under the user's .yoraito-recon folder). Deleting that folder starts over. Nothing is uploaded unless an AI provider is configured, and then only questions and result summaries are sent.

## CLI and MCP server
The command line (yoraito-recon) can ingest, match, report, export and show the dashboard, checks, sign-off and queries. The MCP server (yoraito-recon-mcp) lets outside AI agents such as Claude Desktop use the same functions; agents may submit for review but cannot approve or reject. The in-app chat does not use MCP; it calls the same underlying functions inside the app.
