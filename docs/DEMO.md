# Relay — demo script

**The problem in one line:** an AI agent can finish with no errors and still be wrong, because a fact it trusted was wrong. Relay asks: *if the agent had known the truth earlier, what would have happened?* Then it repairs only what it must, with approval, and proves the result.

**Setup.** Start the server and open http://127.0.0.1:8000, or open the hosted copy. Click **New case**.

## Time Travel (about 3 minutes)

| # | Click | Say |
|---|---|---|
| 0 | — | "Four agents onboarded two approved suppliers, drafted an order, reserved budget and sent a notice. Their lookup table had one wrong row." |
| 1 | **Check → Run the agent** | "Six actions, no errors. Relay reads the purchasing system itself: Aster Services is missing." |
| 2 | **Time Travel** tab → row *Vendor mapping: Services* | "Every fact the agents used is versioned. This one is v1, unverified, and one decision consumed it through a recorded edge. The approved register disagrees." |
| 3 | **Look up** (simulated; *live* with a Crustdata key) | "Outside evidence sits beside internal evidence. It's advisory: a public match is never an approval." |
| 4 | **Simulate correction** | "Left is what the agent knew, right is the truth. Historical correction means it was always wrong. Simulation is read-only." |
| 5 | **Simulate impact** | "Watch it propagate through real dependency edges. 6 decisions examined, 4 change, 2 untouched, 0 writes. D3 is policy-derived: V02 isn't approved for purchasing. ₹45,000 is exposed once, not twice." |
| 6 | Click the red **G2** node | "The evidence version it read, the rule it ran, what it decided and what it would decide now. The reuse becomes a registration." |
| 7 | Scroll to **Execution diff** | "Like a code diff of the business. Plus is a missing supplier, minus is an order, a hold and a notice that shouldn't exist. The notice is irreversible." |
| 8 | **Review recovery plan → Confirm correction** | "Now it's real. v2 is appended and v1 is kept. Four decisions are stale and can't feed new work. The plan is built from the current state." |
| 9 | **Approve recovery plan → Execute approved recovery** | "Pause before release, register V02 without purchase approval, escalate the sent notice. Each step is read back." |
| 10 | **Replay recovery** | "2 of 2 suppliers present, budget back to ₹1,00,000, PO-8 and S1 untouched. Running it again makes 0 writes and 0 duplicates. One exception stays open for a person, on purpose." |

**Optional "break it" moment** (before step 9): open **Break it on purpose → Outside edit: issue the draft order**, then click **Execute**. Relay refuses with STALE_PLAN and changes nothing. **Refresh stale plan** rebuilds the plan from the current state.

**Not retroactive:** simulate the same change as **New information** (effective today). Four decisions are reachable, none are invalidated, and all four are "not yet in effect".

Close: *"Relay. Time travel for AI agents: find every decision a bad fact touched, show what should have happened, repair only what's safe, and prove it."*

## Original four-step flow

The Check → Investigate → Review the fix → Prove it tabs still run the v2 story unchanged. The guide bar under the tabs walks through it.

**Fallbacks:** click **New case**; use the hosted copy (same engine in the browser); or run `python -m pytest -q` (86 passed, 2 UI tests skipped without Playwright).
