# Sample data

> Looking for one test per match type (exact, partial, fuzzy, many-to-many, 3-way, opposite signs)?
> See [scenarios/](scenarios/README.md). The files in this folder are a single mixed example.

Drop `gl.csv` (**General Ledger**) and `bank.csv` (**Bank Statement**) on the Reconcile page, click **Upload files**, then **Run matching**.
Each row was designed to trigger a specific behaviour:

| GL | Bank | Expected result |
|---|---|---|
| INV-1001, Acme, 1,250.00 | `INV-1001` 1,250.00 (US date `10/01/2026`) | **Exact** match (same reference; the bank date is normalised from `MM/DD/YYYY`) |
| INV-1004, Umbrella, 2,200.50 | `INV-1004` 2,200.50 | **Exact** match |
| INV-1002, Globex Inc, 4,800.00 (Oct 3) | "Globex Inc wire", no reference (Oct 4) | **Fuzzy** match (amount + 1 day + similar name) |
| INV-1003, Initech, 999.00 | "Initech" 999.00, no reference | **Fuzzy** match |
| INV-1005, Stark, 1,000.00 | 400.00 + 600.00 (two part-payments) | **Partial** match (1 GL item = 2 bank items) |
| INV-1007, Hooli, 780.00 (Oct 14) | "Hooli" 780.00 (Oct 25) | Exception: **date mismatch** (11 days apart, tolerance 3) |
| INV-1008, Pied Piper, 515.75 | "Pied Piper" 515.00 | Exception: **amount mismatch** (off by 0.75) |
| INV-1006, Wayne, 310.00 | — | Exception: **unmatched** (nothing on the bank side) |
| — | "Unknown deposit" 333.33 | Exception: **unmatched** (nothing in the GL) |

**Verified results with the default settings (2 sources):** 5 match groups (2 exact, 2 fuzzy, 1 partial),
**11 of 17 transactions matched (64.7%)**, and **6 exceptions** — each leftover shows up once per side:
date mismatch ×2 (Hooli), amount mismatch ×2 (Pied Piper), unmatched ×2 (Wayne in the GL, "Unknown deposit" at the bank).

Add `subledger.csv` (type **Subledger**) as a **third source** and re-run to see N-way matching.
**Verified:** INV-1001 and INV-1004 become 3-member groups (GL + Bank + Subledger), the subledger-only invoice
INV-1009 becomes an extra exception → 5 groups, 13 of 20 matched (65.0%), 7 exceptions.
(The UI shows a banner telling you to re-run after you add a source.)

Things to try in the UI: dismiss or resolve an exception, re-run matching (your decisions are kept),
set the date tolerance to 15 days (Hooli then matches → 6 groups, 13 of 17, 76.5%, 4 exceptions — verified),
download the Excel reconciliation sheet, and look at the saved run under **History**.
