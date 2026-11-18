# Test scenarios

One folder per match type. Each was run through the engine with the **default settings**
(amount tolerance 0.01, date tolerance 3 days, name similarity 0.8) and the numbers below are pinned by
`tests/test_scenarios.py`, so they cannot go stale.

**How to test a scenario in the browser** (http://localhost:17843):

1. On the **Reconcile** page, click **Remove** on any files already added (or just start with an empty list).
   Past runs stay in **History**.
2. Drop the scenario's `gl.csv` and `bank.csv` onto the upload area (for `6-three-way` also `subledger.csv`; `8-razorpay-three-way` has `bookings.csv`, `razorpay.csv`, `bank.csv`).
   The type (General Ledger / Bank Statement / Subledger) is guessed from the file name — check it.
3. Click **Upload files**, then **Run matching**.
4. Compare the stat tiles and the **Matched** / **Needs review** tabs with the table below.
5. Click **Download reconciliation sheet (.xlsx)**, then open **History** to see the run saved there.

| Folder | What it tests | Expected result |
|---|---|---|
| `1-full-match` | **Exact** — same reference, amount, date | 6 exact groups, 12 of 12 matched (100%), 0 exceptions. Includes `inv 2002` vs `INV-2002`, `INV2004` vs `INV-2004`, upper-case vendor, bank dates 2 days late — all still exact. |
| `2-partial` | **Partial** — one item = sum of several | 2 partial groups, 8 of 8 matched, 0 exceptions. (a) GL `INV-3001` 3,000 = bank 1,000 + 1,200 + 800 (one invoice paid in 3 instalments). (b) Bank batch deposit 5,000 = GL 2,000 + 1,800 + 1,200 (one deposit covers 3 invoices). |
| `3-fuzzy` | **Fuzzy** — no reference, similar name | 4 fuzzy groups, 8 of 10 matched (80%), 2 exceptions (`Name differs` ×2). `Acme Corporation`↔`Acme Corp`, `Globex Inc`↔`Globex Inc wire`, `Umbrella LLC`↔`Umbrella LLC Intl` match. `Soylent Corp` vs `Initrode Ltd` has the same amount and date but a different name, so it is **not** matched. |
| `4-mixed-all-types` | **Everything together** | 5 groups (2 exact, 1 fuzzy, 2 partial), 13 of 19 matched (68.4%), 6 exceptions: date too far apart ×2 (Raviga, 14 days), amount differs ×2 (Aviato, off by 0.75), no counterpart ×2 (Wayne in the GL, "Unknown deposit" at the bank). |
| `5-many-to-many` | **Combination** — several items = several items | 1 combination group, 4 of 4 matched, 0 exceptions. GL 300 + 700 equals bank 400 + 600 (same vendor, dates 1 day apart). |
| `6-three-way` | **N-way (3 sources)** | 4 exact groups, 10 of 11 matched (90.9%), 1 exception. `INV-6001` and `INV-6002` are 3-member groups (GL+Bank+Subledger); `INV-6003` is GL+Bank only; `INV-6004` is GL+Subledger only; subledger-only `INV-6009` is the exception. |
| `7-opposite-signs` | **Sign handling** | By default 0 matched (GL payments are negative, bank debits positive) and 6 exceptions. Tick **Ignore the +/− sign** and re-run: 3 exact groups, 100%. |
| `8-razorpay-three-way` | **Messy files + totals** | Bookings + Razorpay payments + a bank statement with a preamble. See its [README](8-razorpay-three-way/README.md): the *Totals* tab is the reconciliation (7 deals balanced, 1 outstanding, 1 overpaid, 3 settlement batches balanced, 1 near miss). |

## Things to try after a run

- **Tolerances:** in `4-mixed-all-types` click the **Loose** preset (or set the date tolerance to `15`) and re-run — Raviga then matches.
- **Exceptions workflow:** on **Needs review**, **Resolve** or **Dismiss** an item with a note, then re-run — your decision is kept.
- **History:** every run is saved. Open it from **History** to see the files, settings and results as they were, and to download the Excel sheet again.
- **Excel sheet:** it contains Summary (status + control totals), Matches (with the amount difference per group), Exceptions, and one sheet per source with a Status / Group column added.
- **Stale banner:** add or remove a file after a run and a banner asks you to re-run.

## How the match types relate

Phases run in this order on whatever is still unmatched: **Exact → Fuzzy → Partial → Combination**.

- *Partial* = one item on one side equals the sum of 2–6 items on the other (either direction), dates within tolerance.
- *Combination* = 2–3 items on one side equal the sum of 2–3 items on the other. Because coincidental sums are
  common in big files, it only pairs items with a similar name and dates within tolerance.
