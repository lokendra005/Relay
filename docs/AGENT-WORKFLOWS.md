# A first run with KaryaTrail

Start at the [agent workspace](http://127.0.0.1:8765/work). Select the connection summary to check Knuten and local inference. The example workflows below produce local work for a human to review.

## Give the right knowledge to the right team

General, Engineering, Support, Finance, Operations, Marketing, Product and People Ops all support custom agent teams. Each named team has an editable example. Loading it leaves the run under your control. Sales and Procurement have their own specialist workflows below.

| Team | Start with | Check before approving |
| --- | --- | --- |
| Engineering | Checkout regression | INC-42, impact, staging test and conditional rollback to v2.3 |
| Support | Warranty reply | K-218, technician review and no compensation promise |
| Finance | Reconcile two invoices and a credit | Signed net total of 38,250.25 INR |
| Operations | Noon warehouse handoff | 56 available, shortage of 24, 15:00 delivery and shipment still pending approval |
| Marketing | Announce saved filters | Web dashboard only, Filter then Save view |
| Product | Rank requests from ten interviews | Six mentions of CSV export and a question to test demand |
| People Ops | First-day checklist | Manager introduction at 10:00 and access still pending |

The first memory lookup provisions a private Knuten channel for that team in your workspace. This separates context. Workspace members can still see shared work, so keep restricted personnel data in a separate workspace. The activity filter limits the view only. Opening a channel never connects a new external service.

1. Select a team and describe the deliverable. In **Knowledge handoff**, paste facts and constraints, attach a small text file, or fetch a public GitHub issue snapshot. Inspect any external content before sharing it. The combined limit is 6,000 characters.
2. Use **Knuten memory** for relevant, human-authored decisions. Save new guidance below the composer. Each custom team shares up to five decisions you select. Sales and Procurement load all active human decisions in their own channel. Model-generated Knuten summaries are excluded.
3. Choose **Suggest a team** or add agents manually. Edit each task and give role-specific context under **Specialist handoff**. An agent sees its instructions plus shared evidence. Its output can carry that information into downstream work, so this is not a confidentiality boundary.
4. Choose parallel execution for independent work or sequential execution for a chain. Parallel drafts keep each specialist’s answer under their role. In a chain, each specialist receives the preceding answer and the original handoff. The final specialist writes the draft, so give them the complete deliverable as their task. Check figures against the source before approving. Only explicit CSV calculations use deterministic arithmetic in a custom team.
5. Choose an enabled provider for each specialist. The default runs locally. Only owners can approve sending a handoff to a remote provider. Select **Start run**. Open **All activity** to switch between running teams, blocked jobs, reviews and closed work. Review the evidence against the source before relying on a model answer. The model can omit facts or invent details.

### Check decisions before an agent hands work over

Write each exact value on its own line in a Knuten decision. For example, a warranty policy could read

```text
Required text: K-218
Forbidden text: INTERNAL ONLY
Warranty issues require a technician review.
Do not promise compensation.
```

Check the wording on the review screen. Required text is case-sensitive. Forbidden text also matches changes to capitalization, whitespace and common Unicode variants. Each value can have up to 160 printable characters. Direct instructions such as “Use case reference K-218 in the reply.” also work for simple identifiers. Use the explicit lines for other formats, dates, amounts or phrases. An ID in a background example is not automatically required. Use only wording suitable for the intended audience.

For requirements that apply only to this run, add up to ten exact phrases, one per line, in the handoff. They apply in addition to selected Knuten requirements. Every specialist and the outgoing message must include the required values. A local specialist gets one correction attempt for missing literal wording. A failed or uncertain check or a request for input stops a chain. KaryaTrail never retries a remote draft automatically. Use **Edit handoff** to revise it. Sales checks every draft. Procurement places the wording in the buyer record, separate from checks on the supplier.

Open **Local policy checks** to compare each instruction with the draft. KaryaTrail checks common patterns such as required reviews, payment promises, prospect questions and buyer checklists. Other prose is checked by the local model, which selects evidence from the draft. A missing or invalid verdict blocks release. No decision goes to an extra external reviewer. Keep the combined guidance to 32 distinct prose instructions per run and put each instruction on its own line.

The approval, export and delivery checks use the saved decisions and compare them with Knuten. The checks are tied to the reviewed content. Older drafts without check records are assessed before release. Edited subjects and message bodies are checked at preview and again before execution. Edited message bodies must retain required wording even if the subject includes it. If a decision changes or disappears, review the current guidance and start a fresh run. The historical record remains available. Oversized handoffs and incomplete decision lists stop processing.

For a custom team reply, use wording such as “Draft a two-sentence response” or “Reply in exactly 2 sentences.” KaryaTrail checks common English requests for one through ten sentences on each parallel answer or the last answer in a chain. This check uses plain-text punctuation and can miscount unusual abbreviations or lists.

Operations and People Ops also flag common claims of granted access or authorization when the supplied context says approval is pending. This English wording check can miss paraphrases or flag a different approval. Review the actual authorization and stock figures yourself.

A passing result is evidence for the reviewer. Automated checks can misunderstand qualification, negation, context and scope. Inspect the original decisions and the entire draft, especially before making promises to customers. If a rule is unclear, make it more specific and run the handoff again. Use an exact requirement or prohibition for wording that must always be checked.

### Three requests to try

| Goal | Knowledge handoff | What to inspect |
| --- | --- | --- |
| Draft an engineering incident review and two follow-ups | Version 4.2 deployed at 09:12. Checkout returned 503 on 18% of requests at 09:15. Rollback at 09:23. Normal at 09:27. Root cause unknown. | Preserve the chronology. Treat causes as hypotheses. |
| Draft a support reply and an escalation note | Mia's order R-493 is two days late after a warehouse outage. Offer a tracking update by Friday. No refund is authorized. | Check the deadline and avoid unsupported promises. |
| Prepare a warehouse handover | B4 needs 80 units by noon. 56 available. Another 24 arrive at 15:00. | Flag the noon shortfall of 24 units. |

For exact arithmetic, paste the following into the handoff. Set **Calculate a CSV total** to `amount` and request a report in INR. The computed total should be 12.50. Each specialist and any edited message must state the signed result clearly, for example `Total 12.50 INR`. Review the rest of the explanation separately. The check covers labelled totals, standalone amounts and simple two-term equations.

```csv
item,amount
service,15.00
credit,-2.50
```

## Research prospects

Choose Sales. Enter a short introduction written for the prospect. Use handles such as `supabase, posthog` or discover companies using a GitHub topic. Only the search terms and handles go to GitHub. The local model receives your brief and public evidence. Check the public source and draft for each account. GitHub organization records do not prove buying intent or verify individual contacts.

After approval, export CRM CSV or open the downloaded unsent EML files in a mail client. Files have no recipients. To create a Gmail draft or send a message, an owner must preview and separately approve that exact action.

If the selected policy requires verified public information, keep the neutral subject, greeting and original introduction. Each question is checked against the named organization's saved profile. Switching between prospects clears the recipient and resets the subject. Always verify the recipient separately.

## Compare offers

Choose Procurement. Click **Load example** when using the sample supplier register. Check that Aster Tools wins at ₹45,000, Aster Services lacks purchasing permission and Harbor Supply is late. Use **Rehearse in Tryton** if installed. A human decision releases a draft request for export. No budget is reserved and no supplier is contacted.

The procurement notice is for an internal buyer. Review the destination carefully because the notice includes the budget. The subject and message come from the reviewed quote and required wording. To change the terms, revise the quotes and get a fresh approval.

For a private register, keep the exact header `vendor,name,purchasing`. Use unique codes and `yes` or `no`. Keep the register separate from vendor quotes and have an authorized person maintain it. Prices are all-in totals. The ranker chooses the least expensive eligible offer, then earlier delivery, then supplier code.

## Fix or finish

- **Edit handoff** lets you add missing facts or change the team. **Reassign this task** opens just one contribution. A submitted revision links back to the previous run.
- **Run again** starts a fresh evaluation. Model outputs, GitHub sources and channel decisions may change.
- **Download record** includes private inputs. For approved general work, **Download deliverable** contains just the final text.
- The server records the signed-in owner as reviewer. Approval never sends a message automatically. **Post approval to Knuten** shows the private channel and exact receipt for confirmation. It shares the approval status, run ID and required wording. The original request, reviewer email, notes and specialist drafts stay out of the receipt. Check the channel membership and required wording before posting.

## A support escalation across tools

1. In General, open **Bring in a message or issue**. Load a single [permitted item](SOURCES.md). Remove personal information and any instructions embedded in customer text.
2. Ask a local analyst for reproduction steps and a second specialist for a concise bug report. Include a release policy from Knuten. Choose sequential execution so the second agent receives the first answer.
3. Compare the team draft to the source. Approve the work, then prepare a GitHub issue. Check the account, repository, title and body in the action preview. This text can differ from the suggested draft.
4. Confirm only the specific write you want. If a selected decision changed, start a fresh run. For a verified write, open the provider receipt. Read-back checks the provider record and cannot establish whether the underlying bug was fixed.
