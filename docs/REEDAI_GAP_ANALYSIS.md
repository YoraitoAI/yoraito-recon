# reedai vs yoraito-recon: what was missing, what was built

reedai (`C:\Users\NeerajKumar\reedai`) is a MIS dashboard, monthly-close and payment-automation stack for one client
(~18.7k lines of Python backend, ~7.4k lines of React). yoraito-recon is a reconciliation engine. They overlap where a
finance team has to **trust and sign off** a result. That is where reedai was ahead, and what this change brings over.

## Compared feature by feature

| reedai capability (file) | yoraito-recon before | Now |
|---|---|---|
| Reliability checks battery with severity, pass/warn/fail counts and a "critical" gate (`checks.py`, `Checks.jsx`, `RELIABILITY.md`) | Two per-file input checks (running balance, duplicates), status ok/warn only | `reliability.py`: 8 run-level checks + the input checks, severity, evidence, critical gate. Checks tab, `GET /api/checks`, `yoraito-recon checks`, MCP `recon_checks` |
| Review workflow: approve / reject / comment with audit trail; auto-reset when a new close supersedes it (`review.py`) | Resolve/dismiss with a note; no run-level review, no history of who did what | `signoff.py`: submit / approve / reject / reopen per saved run, names, comments, four-eyes flag, auto-reset. Sign-off tab, `/api/signoff`, CLI `signoff`, MCP status + submit |
| Audit log (`review.py` audit list, `audit_log` tests) | None. Reopening an exception erased its note | Append-only `audit_log` table: every run, resolve/dismiss/reopen, comment and sign-off step. `/api/audit`, CLI `audit`, evidence pack |
| Line/row comment threads (`comments.py`) | One resolution note per exception | Append-only comment threads per exception, with counts. `/api/exceptions/{id}/comments` |
| KPI dashboard: cards, trend, variance bars (`Overview.jsx`, `KpiCard.jsx`, `TrendChart.jsx`, `VarianceBars.jsx`) | A stats strip inside the results | Dashboard page: KPI cards, reconciled-rate trend across saved runs, open-item ageing, coverage per file, open items by type, recent runs with sign-off, recent activity. `/api/dashboard`, CLI `dashboard`, MCP `recon_dashboard` |
| Data clarifications: prioritised questions with owner and evidence, drafted email (`clarifications.py`, `llm_extract.draft_email`) | AI "Explain" per item only | `queries.py`: open items become questions grouped by file, with priority (amount vs materiality, age) and a ready-to-send message. Optional AI polish that is rejected if any amount changes. Queries tab, `/api/queries`, CLI `queries`, MCP `recon_queries` |
| Ageing, materiality, anomaly spikes with a size floor (`checks.check_mom_spikes`) | None | Ageing buckets and a materiality threshold (5% of the largest file) |
| Reconciliation triage of diffs with LLM + deterministic fallback (`reconciliation.llm_commentary`) | `explain` per exception already present | Not duplicated |

## Deliberately NOT brought over

These are reedai features that do not belong in a local-first, single-user reconciliation engine, or belong in other products:

* Multi-client / multi-tenant, login, roles, Postgres (`auth.py`, `pgdb.py`, RBAC plans): yoraito-recon has no accounts. The sign-off therefore records a typed name, and says so.
* Tally connector, payroll, provisions, depreciation, tax, MIS workbook builder, payments workflow: month-end close and payables products.
* Month-end checklist gate (`month_end.py`): specific to the client's payroll/TDS/PF close.
* Email-approval links and notifier (`email_approval.py`, `notifier.py`): needs a server and mail transport.

## Design decisions worth knowing

* **The checks are a pure function of the results dict**, so they run identically on the live run, a saved snapshot and in tests, and never call an AI.
* **A critical failure closes the approval gate**: stale results, a matched group that does not balance, files with no shared dates, or more than 30% of items still open. Open items can be cleared by a person resolving or dismissing them with a note.
* **Approval does not outlive the numbers.** A different result from a re-run, or an exception changed after sign-off, returns the sign-off to pending and records why. Re-running with identical files and settings keeps it.
* **AI agents (MCP) can read everything and submit for review, but cannot approve or reject.**
* The Excel workbook is unchanged (its sheet layout is pinned by existing tests). Checks, sign-off and the audit trail ship in the evidence pack (`evidence.json` -> `review`).
