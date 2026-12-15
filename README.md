# Syncora

**A spare-parts planning SaaS for construction-equipment dealers in India - and the technical-support
desk behind it, where AI agents investigate customer tickets and a human approves every fix.**

> **Disclaimer:** Syncora is a fictional product and company. This project is inspired by the
> aftermarket service-parts domain and is **not affiliated with, endorsed by, or connected to any real
> company**. The customer (Vindhya Earthmovers Ltd), dealers, suppliers, parts, prices and data are all invented.

![AI investigation of a customer ticket, waiting for human approval](docs/screenshots/tickets-ai.png)

## What it is

Syncora has two halves:

**1. The product** - what an aftermarket parts platform does for an equipment maker and its dealers:

| Feature | What it does |
|---|---|
| **Inventory** | Forecasts demand (3-month moving average x monsoon seasonality) and suggests orders across a multi-echelon network: suppliers -> central warehouse (Pune) -> regional warehouses (Delhi, Chennai) -> 4 dealers. Safety stock, lead times, pack-size rounding, part supersession. |
| **Retail** | The dealer's view: what to reorder, which parts will run out before a delivery can arrive, dead stock (no sale in 90+ days), and which nearby dealer has spare stock. |
| **Price** | Supplier costs in INR, GBP and EUR converted with daily exchange rates, margin rules per part class, retail capped near the cheapest competitor, and a nightly price file for the customer's ERP. |

**2. The support operation around it** - what a Technical Support Engineer works with every day:

- **Nightly jobs** that import the customer's SAP files with validation, then plan, price and export -
  every step logged to `job_runs` / `app_logs` with clear error codes (`IMP-004`, `PLN-003`, `EXP-001` ...).
- **Six failure scenarios** you can inject with one click - a duplicate sales file, a missing file, a wrong
  pack size, a broken supersession, a wrong exchange rate, and a real platform bug.
- **Support tickets** with P1-P4 priorities, SLA clocks (paused while waiting on the customer) and a strict status flow.
  Each injected failure makes a "customer" raise a vague, realistic ticket.
- **Four AI agents** (OpenAI Agents SDK) - Triage, Investigator, RCA and Resolver - that investigate the ticket with
  **read-only** tools, decide whether it is a *customer data issue* or a *platform bug*, and propose a fix plus a
  customer reply. **A human approves**, then plain Python applies the fix, re-runs the jobs and verifies it -
  or writes an engineering bug report.
- **Automatic documentation** after approval: an RCA report, a runbook per kind of problem (updated on every
  recurrence) and a knowledge-base article - which the investigator finds the next time.

## Why I built it

To practise - end to end - the work of a Technical Support Engineer on a B2B SaaS product: understanding the
customer's business, reading logs and job history, writing SQL to find evidence, separating *"your data is
wrong"* from *"our software is wrong"*, working to SLAs, writing to customers, and documenting RCAs and runbooks.
And to show how AI can speed that work up **without** being allowed to change production data on its own.

## The 3-minute demo

1. **Break things** -> inject *3. Wrong pack size*. The nightly job runs; a dealer raises *"Syncora asking us to order 500 bucket teeth??"*.
2. **Tickets** -> open the ticket. Both SLA clocks are counting down.
3. **Run AI investigation**. Watch the agents work: job runs -> warning logs -> knowledge base -> part master data and
   its change history -> SQL on the recommendations. Verdict: *SAP changed the pack size from 5 to 500 - customer data, not a bug.*
4. Review the evidence, the **exact change** (checked by the platform, not written by the AI) and the drafted reply. Edit it if you like.
5. **Approve**. The fix is applied with an audit trail, the nightly jobs re-run, a health check proves the symptom is gone,
   the ticket is resolved and the reply sent.
6. **Knowledge base** -> the RCA report and the new runbook *"Wrong pack size in part master data"* are already there.

Try scenario **6** too: the AI recognises that the customer's data is valid and the export is at fault, and escalates
it to engineering with a bug report instead of "fixing" the customer's data.

## Screenshots

| | |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) **Dashboard** - nightly status, health checks, open tickets, monsoon seasonality | ![Ticket queue and SLA clocks](docs/screenshots/tickets-queue.png) **Tickets** - queue, live SLA clocks, conversation, manual workflow |
| ![Inventory](docs/screenshots/inventory.png) **Inventory** - one part through the network, with the worked calculation | ![Break things](docs/screenshots/break-things.png) **Break things** - inject and reset the six failure scenarios |

## Quick start

Requires Python 3.11+ (developed on 3.12).

```bash
python -m venv .venv
.venv\Scripts\activate              # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env              # then put your OpenAI key in .env  (macOS/Linux: cp)
python scripts/setup_db.py          # builds db/syncora.db from data/seed and runs the first nightly job
streamlit run app.py                # opens the app in your browser
pytest                              # 52 tests, no OpenAI calls
```

Everything except the AI investigation works without an OpenAI key. `python scripts/setup_db.py` always
returns to the same clean state.

### Command line

Every feature also works without the UI:

| Command | What it does |
|---|---|
| `python -m syncora.inventory` | forecast and suggested orders |
| `python -m syncora.retail` | dealer view, dead stock, nearby stock |
| `python -m syncora.pricing` | price list and ERP export |
| `python -m syncora.jobs` | run the nightly job and show its logs |
| `python scripts/scenario.py list \| inject 3 \| reset 3 \| reset all` | failure scenarios |
| `python -m syncora.tickets [TCK-1004]` | ticket queue with SLA status, or one ticket's history |
| `python scripts/investigate.py run TCK-1004` | run the four agents (changes nothing) |
| `python scripts/investigate.py approve 1 --by "Your Name"` | apply, re-run, verify, document |
| `python -m syncora.knowledge 1` | re-write the documents for an approved investigation |

## The six failure scenarios

| # | What happens | Customer sees | Error code | Root cause type |
|---|---|---|---|---|
| 1 | SAP re-sends 3 months of sales | forecasts and orders double | `IMP-004`, `PLN-004` | customer data |
| 2 | Yesterday's sales file never arrives | stale forecast, a fleet sale missing | `IMP-002`, `PLN-001` | customer data |
| 3 | Pack size typed as 500 instead of 5 | dealers told to order 500 bucket teeth | `PLN-003` | customer data |
| 4 | New part created without its supersession link | new oil filter forecasts zero | `PLN-002` | customer data |
| 5 | GBP rate arrives as 1.1985 instead of 119.85 | a ₹1.8 lakh pump priced at ₹1,832 | `PRC-002` | customer data |
| 6 | A valid "Ø" in a description crashes the ASCII-only export | ERP keeps the old price | `EXP-001` | **platform bug** |

## How the AI is kept safe

- **Read-only by construction.** The investigator's SQL runs on a read-only SQLite connection with an *authorizer*:
  the database engine itself refuses every write, and refuses reads of the support tables (which hold the demo's answer key).
  Queries are capped at 50 rows and 5 seconds.
- **A fixed fix catalogue.** The Resolver can only *choose* one of seven known fixes - it never writes SQL that changes data.
- **The platform checks the AI.** Every proposal is validated against live data (refusing, for example, to delete the
  *original* sales file instead of the duplicate) and shown as an exact preview. A refused proposal gets one retry.
- **A human approves** every change and every customer reply - and can edit the reply first.
- **Verified, then documented.** After a fix the jobs re-run and the same health check that detected the problem must
  pass; only then is the ticket resolved. Only approved, verified work becomes knowledge.

## Project structure

```
app.py                  Streamlit entry point (sidebar + navigation)
app_pages/              one file per page - no business logic, they call the syncora package
syncora/
  config.py             every path, date and business constant
  inventory.py          forecast, safety stock, multi-echelon suggested orders, supersession
  retail.py             dealer view, stock-out risk, dead stock, nearby stock
  fx.py, pricing.py     currency conversion, price rules, competitor cap, ERP export
  jobs.py, logs.py      nightly import/validation/orchestration, job_runs + app_logs
  errors.py, health.py  error codes; data health checks shared by jobs, scenarios, fixes and the UI
  masterdata.py         master data changes with an audit trail
  scenarios.py          inject / reset the six failure scenarios
  tickets.py            priorities, SLA clocks with pause, status flow, ticket history
  sample_tickets.py     the customers' tickets for each scenario + sample history
  ai/                   tools.py (read-only tools), roles.py (4 agents), investigation.py (run, approve, reject)
  fixes.py              the fix catalogue: preview, apply, verify
  knowledge.py          RCA reports, runbooks, KB articles, bug reports
db/schema.sql           17 tables
data/seed/              master data + 12 months of daily sales (generated by scripts/generate_seed.py)
docs/                   architecture, features, database, interview notes; generated rca/, runbooks/, bug_reports/
tests/                  52 tests: formulas, jobs, scenarios, tickets, AI guard rails, every app page
```

## Documentation

- [Architecture](docs/architecture.md) - components, data flow and the AI investigation (mermaid diagrams)
- [Features and formulas](docs/features.md) - every calculation with a worked example from the data
- [Database](docs/database.md) - all tables, relationships and a support engineer's SQL cheat sheet
- [Interview notes](docs/interview_notes.md) - how I explain the project, scenario walk-throughs, questions and answers

## Tech stack

Python 3.12 · SQLite · pandas · Streamlit · OpenAI Agents SDK · pytest. No web framework, vector database or
containers - one `requirements.txt` and two commands to run.
