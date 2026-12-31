# Relay Cutover

An independent open-payables check for ERP implementation teams. Compare the source ledger and the actual destination export against a supplier list that finance approved separately. Importer configuration can repeat the same mistake the checker needs to catch.

## Run locally

On this Mac, double-click **Start Relay.command**. Use **Stop Relay.command** before ejecting the drive. The first launch on a fresh checkout needs Python 3.10+ and an internet connection to install dependencies. For other systems, use the repository's Python environment and run `python -m cutover` from the root. Visit [Cutover](http://127.0.0.1:8765/cutover). Ctrl+C stops a foreground run.

## Rehearse with the example

1. Choose **Try the demo** on the landing page. Aster Industries is fictional. The combined ₹1,00,000 and both supplier balances match. Open either crossed invoice to see the source, approved supplier ID and actual destination with CSV line numbers.
2. **Check revised import**. Both supplier issues disappear. INV-1044 now has a February due date instead of January. Click its row to see the change.
3. **Check final import**. All three invoices match. Use the run selector to look back, or **Export review** to download any snapshot.
4. To try signing off, use **New review** with [source.csv](../cutover/web/examples/source.csv), [approved.csv](../cutover/web/examples/approved.csv) and [import.csv](../cutover/web/examples/import.csv). Recheck with [retry.csv](../cutover/web/examples/retry.csv) and [corrected.csv](../cutover/web/examples/corrected.csv).

## Review a migration

- Scope both exports to the same company, cutoff and open bills. Keep a stable, globally unique invoice ID through import. If the importer regenerates IDs, export the retained legacy reference. Stop if suppliers reuse invoice numbers and there is no reliable unique key.
- If finance can provide an independent count of open invoices for this cutoff, enter it under **Expected invoice count**. Relay checks the number of distinct source IDs before saving a run and records the result in the evidence. A shared omission can otherwise be invisible. A missing bill replaced by a different bill can still produce the same count.
- Use a single header line, UTF-8, comma delimiter, 1–10,000 data rows, up to 4 MiB per file and up to 150 columns. Pick the matching headings in the upload form. Keep IDs as text so leading zeros survive. Values are trimmed and compared case-sensitively. Export positive balances, up to 14 digits before the decimal, up to two decimals, no thousands separators. Use ISO dates such as 2027-01-31.
- The ledgers need invoice ID, supplier ID in their respective system, outstanding amount, currency and due date. Supported currencies are INR, USD, GBP, EUR, AED, SGD, CAD and AUD. Each supplier and currency combination has its own balance. No conversion, partial allocations, zero balances or credit notes.
- Each used legacy supplier must appear once in the map with its approved ERP ID. Several legacy suppliers can merge into one target. A missing or duplicate mapping prevents confirmation. Only the first two conflicting mapping rows are cited. Retain the original input files.
- Status applies to invoice IDs. Duplicate or missing rows, destination-only bills and incorrect fields block review. An unambiguous reciprocal supplier mismatch with equal amounts is highlighted as a pair. This describes the observed assignments. The importer’s root cause still needs investigation.
- Correct mistakes upstream. **Recheck ERP export** keeps the first two inputs fixed. A repeat of the latest file bytes with the same column mapping reuses that run. An older issue that changes type on the same invoice is still counted as open. Row order alone has no effect on field comparisons. If finance changes the baseline, start a new review.
- The reviewer should independently confirm completeness, cutoff and the supplier map. A clean latest run enables **Record sign-off**. Any subsequent changed export needs a fresh decision. Choose the company name to reopen reviews. **Evidence** contains input hashes, column selections and the delete action.

## Handoff and data boundaries

The ZIP contains a printable offline `review.html` (use Print → Save as PDF), `exceptions.csv` for follow-up and `evidence.json` with selected values and file fingerprints. Import CSV columns as text in spreadsheets to preserve IDs. Some spreadsheet formula prefixes are escaped. Treat the ZIP and printouts as client data.

The sample is public. Saved reviews require a workspace account. Only an owner can record a sign-off or delete a review. The sign-off is an account record and does not authorize ERP payments. The server listens on loopback. Anyone with local access may be able to read or modify records. Use a controlled, encrypted device. Selected records are stored outside the checkout in `~/.relay-cutover/reviews.db`. Set `RELAY_CUTOVER_DIR` before a foreground launch for a different private data directory. Deletion removes the review from the workspace. Copies, backups and exports must be managed separately.

Without independent controls, the checker cannot detect omissions shared by both files. It cannot prove that a map was independently approved, verify unselected fields or authorize a payment.
