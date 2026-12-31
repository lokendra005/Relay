"""Shared team channels and editable starting points. Loading one never starts a run."""
from typing import Literal, get_args

TeamChannel = Literal["general", "engineering", "support", "finance", "operations", "marketing", "product", "people"]
Channel = Literal[TeamChannel, "sales", "procurement"]
TEAM_CHANNELS = get_args(TeamChannel)


def _starter(channel, label, description, brief, context, first, second, *, keep=(), total_column=""):
    return dict(channel=channel, label=label, description=description, example=dict(
        channel=channel, brief=brief, context=context, mode="sequential", total_column=total_column, must_include=list(keep),
        assignments=[dict(role=role, task=task, provider="local") for role, task in (first, second)]))


STARTERS = [
    _starter("engineering", "Engineering", "Turn a release incident into a reproducible issue and rollback plan.",
             "Draft an internal GitHub issue about checkout failures after release v2.4.",
             "Incident INC-42. After v2.4, checkout failures rose from 1% to 6%. The cause is unknown. "
             "The last stable release is v2.3. Test by replaying checkout in staging. Proposed rollback plan: restore v2.3 if the regression is confirmed.",
             ("Incident analyst", "Identify the impact, the change in percentage points and a staging test."),
             ("Release lead", "Include INC-42, observed impact, reproduction steps and a proposed rollback to v2.3. Keep cause unknown."), keep=("INC-42", "v2.3")),
    _starter("support", "Support", "Draft a customer reply that keeps the case reference and the next step.",
             "Write a two-sentence warranty reply for case K-218.",
             "The product stopped working. Cause unknown. A technician must review case K-218. "
             "No compensation or timeline is authorized.",
             ("Case analyst", "Identify the case ID, required technician review and unknown facts."),
             ("Support lead", "Write just the reply. Include K-218 and confirm a technician review is required. Omit promises and timelines."), keep=("K-218", "technician review")),
    _starter("finance", "Finance", "Reconcile a CSV with signed amounts and check the total before sharing.",
             "Calculate the net invoice total in INR after applying the credit.",
             "invoice,net\nA,14250.50\nB,25000.00\ncredit,-1000.25",
             ("Reconciliation analyst", "State the verified signed total after the credit. Use the label Total."),
             ("Finance reviewer", "Check the sign of the credit. Give the verified net amount as Total followed by the number and INR. No payment claims."),
             total_column="net"),
    _starter("operations", "Operations", "Find a delivery gap and prepare a shift handoff.",
             "Write a two-sentence handoff with the noon shortfall for B4 and the next delivery.",
             "B4 needs 80 units by noon. With 56 units available, the verified shortage is 24 units. Next delivery reaches the warehouse at 15:00. "
             "Partial shipment pending approval.",
             ("Inventory analyst", "Report 56 units available and a shortage of 24 units, the next delivery time and partial shipment pending approval."),
             ("Shift lead", "Keep 56 units available and a shortage of 24 units together. State the next delivery time and partial shipment pending approval."),
             keep=("56 units", "shortage of 24 units", "15:00", "pending approval")),
    _starter("marketing", "Marketing", "Turn confirmed release notes into a customer announcement.",
             "Write a two-sentence customer announcement for saved filters.",
             "Saved filters are available now on the web dashboard. Users choose Filter, then Save view. "
             "This announcement covers the web dashboard only.",
             ("Release editor", "Write the announcement to web users in the second person. Explain the two steps."),
             ("Copywriter", "Speak directly to users. Say what they can now do and how to use Filter and Save view. Return only the announcement."),
             keep=("Save view",)),
    _starter("product", "Product", "Use customer feedback to recommend the next product experiment.",
             "Recommend which request to investigate first and propose a validation question.",
             "From ten interviews, six teams requested CSV export, three asked for dark mode and one asked for custom icons. "
             "No delivery dates or pricing decisions were made.",
             ("Research analyst", "Rank the three requests by count. Note the small sample."),
             ("Product lead", "Recommend the strongest request with evidence from the ten interviews and one question to test demand."),
             keep=("CSV export",)),
    _starter("people", "People Ops", "Coordinate onboarding tasks without assuming access has been granted.",
             "Prepare a first-day onboarding checklist for a new teammate.",
             "Laptop assigned by IT. Account access pending manager approval. Manager to introduce the team at 10:00. "
             "People Ops will share the handbook.",
             ("Onboarding coordinator", "Identify owners, completed tasks and pending approvals."),
             ("Team lead", "List each fact once. Keep access pending manager approval. Do not instruct anyone to enable it."),
             keep=("10:00", "pending manager approval")),
]
