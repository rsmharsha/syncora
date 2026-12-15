# Architecture

Syncora is a single Python package (`syncora/`) on top of one SQLite database, with a Streamlit UI
and a command line on top. There is no web server, queue or scheduler: the "nightly job" is a
function you run from the UI, the CLI or `setup_db.py`.

## 1. Data flow

The customer's systems are simulated: SAP drops CSV files into `data/inbound/` and changes master data;
the ERP picks up the price file from `data/outbound/`.

```mermaid
flowchart LR
    subgraph customer["Customer systems (simulated)"]
        SAP["SAP<br/>daily sales files<br/>exchange-rate files<br/>part master data"]
        ERP["ERP<br/>loads the price file"]
    end

    subgraph nightly["Nightly job - syncora/jobs.py"]
        direction TB
        IMP["1. import_files<br/>validate rows, load,<br/>archive the file"]
        PLN["2. planning<br/>forecast +<br/>suggested orders"]
        PRC["3. pricing<br/>FX + rules +<br/>competitor cap"]
        EXP["4. price_export<br/>erp_price_export.csv"]
        IMP --> PLN --> PRC --> EXP
    end

    DB[("SQLite<br/>db/syncora.db")]
    HC["Health checks<br/>syncora/health.py"]
    UI["Streamlit app<br/>+ CLI"]

    SAP -- "data/inbound/*.csv" --> IMP
    SAP -- "master data changes<br/>(with audit trail)" --> DB
    IMP -- "sales, exchange_rates" --> DB
    PLN -- recommendations --> DB
    PRC -- price_list --> DB
    nightly -- "job_runs + app_logs<br/>(error codes)" --> DB
    EXP -- "data/outbound/" --> ERP
    DB --> HC
    HC -- "warnings with error codes" --> nightly
    DB --> UI
```

Rules that keep the pipeline predictable:

- **Fixed business date** (`config.BUSINESS_DATE = 2026-12-01`). The nightly run processes sales up to the
  day before, so demos, tests and documents always show the same numbers. Operational timestamps
  (logs, tickets, SLA clocks) use the real clock.
- **A failed step does not stop the next one.** If the import fails, planning still runs on yesterday's data
  and logs `PLN-001` (stale forecast) - exactly the kind of chain a support engineer has to untangle.
- **Every step writes one `job_runs` row and detailed `app_logs` lines.** Status is FAILED if any error was
  logged, WARNING if any warning, otherwise SUCCESS. The `nightly` row carries the worst status.
- **Health checks are defined once** (`health.py`) and reused by the jobs (to log warnings), the scenarios
  (to say whether a failure is active), the fix verifier (to prove a fix worked) and the dashboard.
- **The ERP export is atomic**: written to a temporary file, then renamed. If it crashes, the ERP keeps the
  previous complete file - which is why scenario 6 shows the *old* price rather than a broken file.

## 2. The parts network (multi-echelon)

```mermaid
flowchart TB
    S1["Suppliers<br/>India (INR) · UK (GBP) · Germany (EUR)"] --> C["CWH-PUNE<br/>central warehouse"]
    C -->|5 days| N["RWH-NORTH<br/>Delhi"]
    C -->|4 days| SO["RWH-SOUTH<br/>Chennai"]
    N -->|2 days| D1["DLR-DELHI<br/>Capital Earthmovers"]
    N -->|3 days| D2["DLR-JAIPUR<br/>Pink City Machinery"]
    SO -->|2 days| D3["DLR-CHENNAI<br/>Coromandel Equipment"]
    SO -->|3 days| D4["DLR-BLR<br/>Garden City Infra"]
    D1 & D2 & D3 & D4 --> CU["Customers<br/>(contractors, fleets)"]
```

Planning runs **bottom-up**: dealers first (from their own sales), then each regional warehouse (its demand
is the sum of its dealers' forecasts, plus the orders its dealers just placed on it), then the central warehouse,
whose orders are the only ones that go to suppliers. Labels are transfer lead times; the central warehouse uses
each part's supplier lead time.

## 3. The support layer

```mermaid
flowchart LR
    F["Failure scenario<br/>(Break things)"] --> J["Nightly job<br/>logs error codes"]
    J --> T["Customer raises<br/>a vague ticket"]
    T --> A["AI investigation<br/>4 agents, read-only"]
    A --> P["Proposal: root cause,<br/>fix from catalogue,<br/>customer reply"]
    P --> V{"Platform validates<br/>+ exact preview"}
    V -- refused --> A
    V --> H{"Human<br/>approves?"}
    H -- reject --> T
    H -- "approve: data fix" --> X["fixes.apply()<br/>change + audit trail<br/>re-run nightly job<br/>verify health check"]
    H -- "approve: platform bug" --> B["Engineering<br/>bug report"]
    X --> R["Ticket Resolved<br/>reply sent"]
    R & B --> K["RCA report<br/>runbook (create/update)<br/>KB article"]
    K -. "search_kb finds it<br/>next time" .-> A
```

### The AI investigation, step by step

```mermaid
sequenceDiagram
    actor Eng as Support engineer
    participant UI as Tickets page
    participant Orc as investigation.py
    participant Tri as Triage agent
    participant Inv as Investigator agent
    participant Tools as Read-only tools
    participant RCA as RCA agent
    participant Res as Resolver agent
    participant Fix as fixes.py

    Eng->>UI: Run AI investigation
    UI->>Orc: run_investigation(ticket)
    Orc->>Tri: ticket text (never the scenario id)
    Tri-->>Orc: priority + feature  (SLA deadlines recalculated)
    Orc->>Inv: ticket + triage
    loop up to ~12 tool calls
        Inv->>Tools: get_job_runs / query_logs / search_kb / get_master_data / run_select_sql
        Tools-->>Inv: rows as CSV text
    end
    Inv-->>Orc: summary + evidence (with sources)
    Orc->>RCA: ticket + evidence
    RCA-->>Orc: root cause, CUSTOMER_DATA or PLATFORM_BUG, error code, symptoms
    Orc->>Res: ticket + root cause + evidence
    Res-->>Orc: fix_id + params, customer reply, reply template, bug report?
    Orc->>Fix: preview(fix_id, params)
    Fix-->>Orc: exact change - or refusal (Resolver retries once)
    Orc-->>UI: AWAITING_APPROVAL (nothing changed, nothing sent)
    Eng->>UI: Approve (optionally edit the reply)
    UI->>Orc: approve()
    Orc->>Fix: apply -> re-run nightly -> verify
    Fix-->>Orc: verified
    Orc-->>UI: ticket Resolved, reply sent, RCA + runbook + KB written
```

The agents run **in a fixed order, orchestrated by plain code** - no agent decides which agent runs next.
That makes every run predictable, cheap (about 17-25k tokens) and easy to explain. Each agent returns a typed
Pydantic object, so the code can validate and store every answer; every tool call and its result is stored in
`investigations.steps` and shown in the UI.

### Guard rails

| Risk | Guard rail | Where |
|---|---|---|
| AI changes or deletes data | SQL runs on a read-only connection (`mode=ro`) **and** a SQLite authorizer that only allows reading | `ai/tools.py` |
| AI reads the demo's answer key | The authorizer denies reads of `tickets`, `ticket_events`, `investigations`; the agents only get the ticket text | `ai/tools.py`, `ai/investigation.py` |
| Runaway query | 50-row cap, 5-second interrupt via a progress handler | `ai/tools.py` |
| AI invents an arbitrary fix | The Resolver's `fix_id` is an enum of 7 catalogue fixes | `ai/roles.py`, `fixes.py` |
| Plausible but wrong fix (e.g. deleting the original file) | `fixes.preview()` validates against live data; the Resolver gets one retry with the reason | `fixes.py` |
| Bug "fixed" by changing valid customer data | A PLATFORM_BUG must be escalated, and only a PLATFORM_BUG may be | `ai/investigation.py` |
| Fix applied but symptom still there | Re-run the nightly job, then the same health check must pass before the ticket is resolved | `fixes.apply()` |
| Wrong analysis becomes "knowledge" | Documents are only written for approved **and** verified (or escalated) investigations | `knowledge.py` |

## 4. Module map

| Module | Responsibility | Used by |
|---|---|---|
| `config.py` | paths, business date, seasonality, thresholds, SLA hours | everything |
| `db.py` | connections (read-only option), `query_df` | everything |
| `inventory.py` | forecast, seasonality, safety stock, supersession, multi-echelon plan | jobs, UI |
| `retail.py` | dealer view, stock-out risk, dead stock, nearby stock | UI |
| `fx.py`, `pricing.py` | INR conversion, price rules, competitor cap, ERP export + sync status | jobs, UI |
| `jobs.py`, `logs.py`, `errors.py` | nightly orchestration, validation, `JobRun` logger, error codes | CLI, UI, scenarios, fixes |
| `health.py` | data health checks | jobs, scenarios, fixes, dashboard |
| `masterdata.py` | master data updates with an audit trail | scenarios, fixes |
| `scenarios.py`, `sample_tickets.py` | inject / reset the failures, the customers' tickets | UI, CLI, tests |
| `tickets.py` | priorities, SLA clocks, status flow, ticket history | UI, AI, knowledge |
| `ai/tools.py`, `ai/roles.py`, `ai/investigation.py` | read-only tools, the 4 agents, orchestration + approval | UI, CLI |
| `fixes.py` | fix catalogue: preview, apply, verify | AI orchestration |
| `knowledge.py` | RCA report, runbook, KB article, bug report | AI orchestration, setup |

The Streamlit pages in `app_pages/` contain no business logic; they call these modules, so the UI, the CLI and
the tests always behave the same.

## 5. Deliberate simplifications

| Real platform | Syncora | Why |
|---|---|---|
| Postgres / cloud warehouse | SQLite file | zero setup; read-only mode and authorizers are built in |
| Scheduler (cron, Airflow) | a function + a button | the job logic and logging are what matter here |
| SFTP / API integration with SAP | CSV files in a folder | same failure modes (missing, duplicate, malformed files) |
| Business-hours SLAs, holidays | 24x7 calendar hours, with a pause while waiting on the customer | easy to explain; the "missed overnight" sample ticket shows the trade-off |
| Authentication, roles | the approver types their name | single-user demo |
