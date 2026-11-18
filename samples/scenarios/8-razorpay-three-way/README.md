# Scenario 8 — bookings, payment-processor payments and a bank statement

A small synthetic travel-agency example: customers pay a **booking** in one or more **payments** through a
processor (Razorpay), and the processor pays out **batches** of payments into the **bank** a day or two later,
net of its fee. The three files are deliberately awkward in the same ways real exports are:

| File | Type | What is awkward |
|---|---|---|
| `bookings.csv` | General Ledger | Two date columns — `data_entry_date` (decoy) and `booking_date` (the right one); the key is `deal_id` |
| `razorpay.csv` | Payment Processor | `Payment ID`, `Booking ID` and `Deal ID` — **Deal ID** is the link; `Net Amount` (what the bank receives) and `Gross Amount` (what the customer paid); a separate `Settlement Date` |
| `bank.csv` | Bank Statement | 11 lines of account details **above** the table, separate `Withdrawl Amt` / `Deposit Amt` columns, day-first dates, summary lines at the bottom |

**What you should see when you upload them** (open *How we read this file* for each): bookings reads `booking_date` and `deal_id`;
razorpay reads `Deal ID`, `Settlement Date`, `Net Amount` and `Gross Amount`; the bank table starts on **line 12** with money-in / money-out columns.

## Expected results

**Transaction matching** barely helps here — 30 transactions compared (the 3 bank withdrawals are out of scope), 2 partial groups, 6 transactions matched. That is correct:
nothing in these files is one-to-one. The **Totals** tab is the real reconciliation, and everything it explains is
removed from the exception list.

**Totals → Bookings vs Razorpay (by reference)** — payments added up per deal, using the gross amount the customer paid:

| Deal | Booking | Paid | Status |
|---|---|---|---|
| …001, …002, …006, …007, …008, …009, …010 | | | **Balanced** (7 deals; …001 in 2 instalments, …006 in 3, …009 in 2) |
| …003 Ira Chatterjee | 150,000 | 50,000 | **Bookings higher** by 100,000 (still outstanding) |
| …004 Kabir Sethi | 60,000 | 65,000 | **Razorpay higher** by 5,000 (overpaid) |
| …005 Tara Bhat | 90,000 | — | **Only in bookings** (nothing paid yet) |
| …099 | — | 30,000 | **Only in Razorpay** (a deal that is not in the bookings file) |

**Totals → Razorpay settlements vs Bank** — each settlement date's net payments added up and compared with one bank credit:

| Settlement date(s) | Razorpay net | Bank credit | Status |
|---|---|---|---|
| 15 Jun | 137,200.00 | 137,200.00 (16 Jun) | **Balanced** |
| 16 Jun | 151,900.00 | 151,900.00 (17 Jun) | **Balanced** |
| 17 Jun + 22 Jun (a weekend in between) | 338,100.00 | 338,100.00 (23 Jun) | **Balanced** — one credit covers two settlement dates |
| 23 Jun | 171,500.00 | 171,000.00 (24 Jun) | **Razorpay higher** by 500 (a near miss — a short settlement to chase) |
| — | — | 100,000 and 90,000 | not part of any settlement — see the third table |

Try the **Download reconciliation sheet** button: each table above is a sheet in the workbook.

**Totals → Bookings outstanding balances paid directly into Bank** — what a booking still owes after Razorpay, matched to bank credits no batch explains:

| Booking | Still outstanding | Bank credit | Evidence |
|---|---|---|---|
| …003 Ira Chatterjee | 100,000 (150,000 booked − 50,000 via Razorpay) | `NEFT-IRA CHATTERJEE-TRIP BALANCE` 100,000 | same amount, paid after booking, **name matches** |
| …005 Tara Bhat | 90,000 (nothing via Razorpay) | `IMPS-TARA BHAT-FULL PAYMENT` 90,000 | same amount, **name matches** |

A credit with the right amount but a different name is **not** paired (round amounts recur between unrelated people).
With enough rows (25+ per side) this step is scored by a Splink model that learns how much a shared name is worth;
with a small file like this one it uses shared name words.

**The columns are found from the data, not from their names:** rename `Deal ID`, `deal_id` or `Settlement Date` in these files and the
same results appear (`tests/test_totals.py::test_batch_column_is_found_from_the_data_not_from_its_name`).
