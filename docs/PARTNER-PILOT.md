# Where Relay fits in a real migration

Offer one independent accounts payable rehearsal to an ERP delivery lead. Start when finance has a cutoff date, the importer preserves invoice IDs and an analyst can export unpaid bills from both systems. Repeat the check on the corrected import before the client accepts it.

## Who uses what today

| Person | Job | Output |
| --- | --- | --- |
| Finance controller | Approve supplier IDs separately from the migration rules. Provide an independent count of open invoices for the same company and cutoff. | A baseline the consultant can check against. |
| Implementation consultant | Choose CSV columns and compare invoice IDs, suppliers, positive outstanding amounts, currencies and due dates. | A list of mismatches with file names and row references. |
| Migration engineer | Fix the import upstream and supply another ERP export. | A comparison showing resolved, new and remaining exceptions. |
| Finance reviewer | Verify scope, confirm the latest clean result and enter a name on the operator's machine. | A printable report, exception CSV and evidence JSON. |

The roles describe a handoff. Relay currently runs on one trusted computer with a single operator. It does not enforce different permissions for these people. Agree how to handle copies of the evidence ZIP. Use redacted data on an encrypted machine for a pilot.

## What the tests demonstrated

| Controlled scenario | Observed outcome |
| --- | --- |
| Browser rehearsal using three posted Tryton exports, 64 bills and 23 suppliers | All supplier balances matched. Relay flagged the two deliberately switched £1,170 bills, detected a newly changed due date after correction and verified the final 64. The test decision persisted on reload in the isolated test database. |
| The same bill missing from both files | Without a control, two remaining bills passed. Entering the independent count of three stopped the review. A matching count alone cannot prove completeness. |
| Synthetic distribution company with 10,000 bills, 250 suppliers and USD and EUR balances | All 500 supplier-currency balances matched. Relay found the two switched invoice IDs including their leading zeros. |
| One bill removed and another repeated to preserve the export length | The downloaded fix list identified one missing invoice and one duplicated ERP ID. The new version did not inherit the previous sign-off. |
| Two copies of the same corrected export submitted concurrently | One new revision was created. An outdated submission with different data was rejected. |
| Screen-sharing the demo with a saved review in the workspace | The example opened without listing saved companies. Opening the workspace restored the saved review. This is presentation separation only. |

[Source ledger for the Tryton exercise](https://www.southkesteven.gov.uk/sites/default/files/2024-04/%C2%A3250%20Report.pdf). The test used a subset of public invoice references, supplier references and net amounts. Open balances, immediate payment terms, mappings and errors were simulated. No customer participated.

## What to build when a buyer needs it

1. **Reusable import profiles.** If a partner spends time remapping the same files every run, remember the selected headings per client and require reconfirmation if the headings change.
2. **Stronger completeness checks.** Compare independent counts and ledger totals by company, cutoff and currency. Scope credit notes, split bills and partial allocations with the controller before supporting them.
3. **Exception ownership.** Give each discrepancy an owner, status and comment history. Require a fresh export to resolve a mismatch.
4. **Multi-user controls.** Before shared hosting, isolate client data, authenticate users, separate preparer and approver roles, log decisions and establish retention rules.
5. **Direct ERP access.** Add a read-only connector only after the same export step repeatedly causes delays and a partner provides a sandbox.

## The first paid trial

Propose ₹15,000 for one company, one rehearsal and one corrected export. First compare Relay with the team's normal checklist on a completed case without seeing their findings. Measure preparation time, review time, false alarms, known issues missed and newly confirmed errors. Include cleanup and reruns in the time comparison. The strongest signal is a paid repeat on another migration.

See the [operator guide](CUTOVER.md) for supported file formats and boundaries.
