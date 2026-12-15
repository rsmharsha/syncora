# Interview notes

How I explain Syncora in a Technical Support Engineer interview - the pitch, the demo, the troubleshooting
stories behind each failure scenario, and the questions I expect.

## The 30-second pitch

> "Syncora is a simplified version of an aftermarket spare-parts SaaS - the kind that tells an equipment maker
> and its dealers what parts to stock, where, and at what price. I built the product side - forecasting,
> multi-echelon replenishment, dealer views, pricing with currency conversion - and then the support side around it:
> nightly integration jobs with logging and error codes, six realistic failures I can inject, tickets with SLAs,
> and AI agents that investigate a ticket with read-only tools and propose a fix. A human approves every change;
> the platform then applies it, re-runs the jobs, verifies the symptom is gone and writes the RCA and runbook."

## The 2-minute demo

1. **Dashboard** - "Everything is green: last night's job succeeded, health checks pass. Note the monsoon dip in demand."
2. **Break things -> inject 3 (wrong pack size)** - "Someone in SAP typed the pallet quantity, 500, as the pack size of a bucket tooth."
3. **Dashboard again** - one health check is red, the nightly run is WARNING with `PLN-003`, and a ticket has arrived.
4. **Tickets** - "The customer just says *'Syncora asks us to order 500 bucket teeth - is the system broken?'* - vague,
   like real tickets. The SLA clocks are running."
5. **Run AI investigation** - walk through the agent steps: job runs -> warning logs -> knowledge base -> master data
   change history (*5 -> 500 by the SAP interface*) -> SQL on the recommendations.
6. **Root cause: customer data**, with the reasoning. **Proposed fix** with the exact change, checked by the platform.
7. **Edit the reply, approve** - fix applied with an audit trail, jobs re-run, verified, ticket resolved.
8. **Knowledge base** - the RCA report and the runbook are already written.
9. If there is time: **scenario 6**, where the AI correctly says *"the customer's data is valid - this is our bug"*.

## How I troubleshoot (the method the project is built around)

1. **Understand the symptom in the customer's words** - what did they expect, what did they see, since when, who else is affected?
2. **Check what changed** - last night's job runs, warnings and errors, files received, master data changes.
3. **Find evidence in the data** - SQL to confirm the exact rows, values and timestamps. No evidence, no conclusion.
4. **Decide: customer data or platform bug?** - did Syncora process the data correctly, and was the data itself correct?
5. **Fix the cause, not the symptom** - and verify the symptom is gone.
6. **Prevent it** - what should the customer (or engineering) change so it doesn't come back?
7. **Communicate** - a clear reply without jargon; an RCA, a runbook, a KB article.

## The six scenarios as troubleshooting stories

### 1. Duplicate sales file - "order suggestions almost doubled overnight" (P2)
- **First checks:** nightly run WARNING; `IMP-004` says 1,298 of 1,298 rows in `sales_2026-09-01_to_2026-11-30_resend.csv`
  repeat rows already loaded from 91 other files; `PLN-004` says total forecast jumped +100%.
- **Evidence:** `SELECT source_file, COUNT(*) ... GROUP BY source_file` shows the resend file covering exactly the 3 forecast months.
- **Root cause / type:** SAP re-sent 3 months of sales - **customer data**. Syncora flagged it but loaded it, by design (the alternative,
  silently dropping rows, is worse).
- **Fix:** back out the rows by `source_file` - which is why sales keep their lineage. Only the *later* copy may be deleted.
- **Prevention:** only send each day once; if a resend is needed, agree it with support first.
- **Discussion point:** should the import reject duplicates instead? Trade-off: a legitimate correction file would then be lost.

### 2. Missing sales file - "a big oil-filter sale isn't showing" (P3)
- **First checks:** `import_files` FAILED with `IMP-002`: `sales_2026-11-30.csv` not received, latest sale 2026-11-29;
  planning WARNING `PLN-001` - it ran on stale data (a failed step doesn't stop the next one).
- **Root cause / type:** the file never left SAP - **customer data / integration on their side**. Not the dealer's billing.
- **Fix:** customer re-sends the file; the next import loads it and planning picks up the 60-unit fleet order.
- **Customer message:** reassure the dealer it wasn't their staff; ask the SAP team why the transfer was missed.

### 3. Wrong pack size - "asked to order 500 bucket teeth??" (P3 -> triaged P2)
- **First checks:** `PLN-003` - order 500 vs forecast 34.7 in Jaipur and 59.0 in Delhi, pack size 500.
- **Evidence:** master data change history: `pack_size 5 -> 500 by SAP_MM_INTERFACE`.
- **Root cause / type:** wrong master data from SAP - **customer data**. The formula is right; rounding up to a pack of 500 is correct behaviour.
- **Fix:** correct the pack size (audited), re-run, verify order sizes are plausible. **Prevention:** correct it in SAP too, or the next interface load brings it back.
- **Why P2:** several dealers, real money at risk, and dealers might approve the order.

### 4. Supersession without history - "new oil filter gets no orders" (P3)
- **First checks:** `PLN-002`: `FLT-OIL-002` has zero forecast at every dealer, no sales history.
- **Evidence:** the new part exists, but `FLT-OIL-001.replaced_by` is empty - nothing links old to new.
- **Root cause / type:** the supersession link was not maintained - **customer data**.
- **Fix:** link old -> new; the old part's history and shelf stock now count for the new part, and the old part is no longer ordered.
- **Domain point:** supersession is everyday life in aftermarket parts - knowing it is what separates a domain-aware support engineer.

### 5. Wrong exchange rate - "prices completely wrong for some parts" (P1)
- **First checks:** `PRC-002`: GBP rate moved from 119.85 to 1.1985 (-99%) in `fx_rates_2026-12-01.csv`.
- **Evidence:** every GBP-sourced part is ~100x too cheap: the ₹1.83 lakh hydraulic pump at ₹1,832. And the price export **succeeded**, so the wrong prices are already in the ERP.
- **Root cause / type:** decimal point slipped two places in the rate file - **customer data**.
- **Fix:** remove the bad rate; pricing falls back to the last valid rate; re-export. Never guess a "correct" rate - ask the customer for one.
- **Why P1:** wrong prices are live for dealers; quotes may already have gone out - the reply asks them to check quotes made today.

### 6. Price export failed - "price change not reaching our ERP" (P2) - the platform bug
- **First checks:** `price_export` FAILED, `EXP-001`: `UnicodeEncodeError: 'ascii' codec can't encode character '\xd8'`.
- **Evidence:** the seal kit's description now contains "Ø" (Ø50 = 50 mm diameter); its new price is in Syncora but the ERP still has the previous file.
- **Root cause / type:** "Ø" is perfectly valid data - the exporter writes ASCII only. **Platform bug.**
- **Action:** escalate to engineering with a bug report (steps to reproduce, expected/actual, evidence, suggested fix: UTF-8 or
  transliteration agreed with the ERP spec). **Workaround** for the customer meanwhile, and an apology.
- **Key point:** the wrong move would be to "fix" the customer's description. Support doesn't change valid customer data to hide our bug.

## Customer data or platform bug? My checklist

- Did the input data match reality? (file contents, master data, rates) -> if not, **customer data**.
- Given that input, did Syncora do what the documentation says? -> if not, **platform bug**.
- Could another customer with valid data hit the same failure? -> if yes, almost certainly a **bug**.
- Either way: the customer gets a clear explanation and an action; a bug also gets a ticket for engineering and a workaround.

## SLAs and priorities

- Priority = **impact x urgency**: is wrong data live, how many dealers/parts, is money at risk, is there a workaround?
  The customer's own priority is a hint (scenario 3 came in as P3 and was rightly raised to P2).
- Two clocks: **first response** (acknowledge fast - even before you know the answer) and **resolution**.
- The resolution clock **pauses while waiting on the customer** - otherwise support is penalised for their delay.
- **TCK-1002** in the sample history missed its response SLA: raised at 18:30, answered at 09:10. Options: on-call cover for
  P1/P2, or business-hours SLAs written into the contract. Good to raise proactively.

## The AI layer - what I'd say about it

- **Why four agents?** Each has one job and a typed output I can check: triage, gather evidence, judge the cause, propose the fix.
  The order is fixed in code - predictable and cheap (about 17-25k tokens per investigation).
- **Why read-only?** An investigation must never make things worse. The database enforces it (read-only connection + authorizer),
  not just the prompt.
- **Why a fix catalogue?** Every change support can make is known, reviewed and tested in advance. The AI chooses; Python validates
  against live data, applies, re-runs and verifies.
- **Why a human approval?** Accountability - and the reply to the customer is still the engineer's words; they can edit it.
- **Hidden answer key:** the demo knows which scenario caused each ticket; the AI can't read it, so it has to find the cause like an engineer.
- **Knowledge loop:** approved RCAs become runbooks and KB articles that the investigator searches next time.
- **Honest limits:** model answers vary between runs; the AI sees only what the tools expose; ticket text and query results are sent to
  OpenAI, so in production I'd check the data-processing agreement, minimise and mask personal data, and evaluate the agents on a fixed
  set of past tickets before trusting them.

## Questions I expect

**"A customer says prices are wrong. What do you do?"**
Acknowledge quickly and ask which parts and since when. Check last night's pricing and export jobs, recent rate files and master data
changes, compare one part's calculation step by step (cost x rate x margin x markup, cap). Decide customer data vs bug, fix or escalate,
check what already went out (ERP, quotes), then explain and prevent.

**"How do you prioritise between several tickets?"**
By impact and urgency with defined P1-P4 criteria, then by SLA time left. A P1 with wrong prices live beats a P3 how-to, even if the P3 is older.

**"The customer insists it's your bug, but it's their data. How do you tell them?"**
With evidence, not opinion: "the file received at 02:00 contained this value; here is the change history". Stay neutral, show what to
change on their side, and offer to re-run as soon as they've fixed it. Then make it easier next time (validation warnings, a runbook).

**"How do you write an RCA?"**
Summary, customer impact, timeline, evidence, root cause and why, fix and verification, prevention, follow-ups. Blameless and factual -
Syncora writes one automatically from the investigation record.

**"What would you check first when a nightly job failed?"**
`job_runs` for the failed step and its error code, then the `app_logs` details (rejected rows, traceback), then what changed:
files received, master data, a deployment.

**"Why SQLite / no FastAPI / no Docker?"**
Scope: the support concepts were the point. Two commands to run it. The same design maps directly to Postgres, a scheduler and an API.

**"What would you improve?"**
See below.

## Limitations and what I'd do next

- Engineering fix for scenario 6 (UTF-8 or agreed transliteration) plus a test with non-ASCII master data.
- Business-hours SLAs and calendars; escalation and on-call alerts on BREACHED / AT RISK tickets.
- A "Waiting on engineering" status, linked to the bug report, so escalated tickets don't sit in Investigating.
- An evaluation set for the agents (all six scenarios plus "nothing is wrong" cases) run on every prompt change.
- Proper authentication and roles (who may approve which fix).
- Real integrations: SFTP/API from SAP with file checksums, so duplicates are blocked at the door.
- Postgres and a scheduler (cron / Airflow) for the nightly job.

## Glossary

| Term | Meaning |
|---|---|
| Aftermarket | the after-sales business of spare parts and service for machines already sold |
| Multi-echelon | stock held at several levels (central -> regional -> dealer), each replenished by the level above |
| Lead time | days from placing an order until the parts arrive |
| Review period | how often a location orders (weekly here) - stock must last until the next order arrives |
| Safety stock | buffer against demand or delivery being worse than forecast |
| Pack size | parts are bought in whole packs/boxes; orders are rounded up to them |
| Supersession | a part replaced by a newer one; history and stock carry over to the new part |
| Dead stock | stock with no sale for a long time (90+ days here) - money tied up on the shelf |
| Seasonality | repeating demand pattern over the year (the monsoon slowdown in Indian construction) |
| SLA | service level agreement - promised response and resolution times |
| RCA | root cause analysis - the write-up of what happened, why, and how to prevent it |
| Runbook | step-by-step instructions to diagnose and fix a known kind of problem |
| Master data | slowly changing reference data (parts, locations, suppliers) - in this story owned by SAP |
