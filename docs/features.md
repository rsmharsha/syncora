# Features and formulas

Every number below comes from the seed data after `python scripts/setup_db.py`, for business date
**2026-12-01** (the nightly run processes sales up to 2026-11-30). All constants live in `syncora/config.py`.

## 1. Inventory planning (`syncora/inventory.py`)

### Forecast

```
average monthly sales = sales of the last 3 full calendar months / 3
seasonality factor    = index of the month being planned / average index of those 3 months
monthly forecast      = average monthly sales x seasonality factor
```

Construction in India slows down in the monsoon, so the seasonal index dips from June to September:

| Month | Jan | Feb | Mar | Apr | May | Jun | Jul | Aug | Sep | Oct | Nov | Dec |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Index | 1.00 | 1.05 | 1.15 | 1.15 | 1.10 | 0.75 | 0.60 | 0.60 | 0.75 | 1.00 | 1.10 | 1.00 |

**Worked example - engine oil filter `FLT-OIL-001` at `DLR-DELHI`**

| | Sep | Oct | Nov |
|---|---|---|---|
| Units sold | 87 | 109 | 202 (includes a 60-unit fleet order on 30 Nov) |

- average monthly sales = (87 + 109 + 202) / 3 = **132.67**
- seasonality factor = Dec 1.00 / ((0.75 + 1.00 + 1.10) / 3) = 1.00 / 0.95 = **1.0526**
- monthly forecast = 132.67 x 1.0526 = **139.65**

### Suggested order

```
daily demand  = monthly forecast / 30
cover demand  = daily demand x (lead time + review period of 7 days)
safety stock  = daily demand x lead time x 0.5
net need      = cover demand + safety stock + children's orders - on hand - on order
suggested     = net need rounded UP to a whole number of packs, never below 0
```

The review period is 7 days because every location orders once a week, so it must hold enough stock to
last until the *next* order arrives. Lead time is the transfer time from the parent warehouse for dealers and
regional warehouses, and the supplier lead time for the central warehouse.

**Worked example - `FLT-OIL-001` at `DLR-DELHI`** (lead time 2 days from RWH-NORTH, pack of 12)

| Step | Calculation | Result |
|---|---|---|
| daily demand | 139.65 / 30 | 4.655 |
| cover demand | 4.655 x (2 + 7) | 41.89 |
| safety stock | 4.655 x 2 x 0.5 | 4.65 |
| net need | 41.89 + 4.65 + 0 - 42 on hand - 0 on order | 4.55 |
| **suggested** | 4.55 -> 1 box of 12 | **12** |

Rounding **up** to the pack size is why a small need can produce a big order - and why a wrong pack size
(scenario 3: 5 -> 500) instantly turns a need of 2.3 bucket teeth into an order of 500.

### Multi-echelon roll-up

Planning runs bottom-up. A warehouse's forecast is the sum of the forecasts of the locations it supplies,
and its *children's orders* are the suggested orders those locations just placed on it.

**Worked example - `FLT-OIL-001` through the network**

| Location | Forecast / month | Lead | Cover | Safety | Children's orders | On hand | On order | Net need | Suggested |
|---|---|---|---|---|---|---|---|---|---|
| DLR-DELHI | 139.65 | 2 | 41.89 | 4.65 | 0 | 42 | 0 | 4.55 | **12** |
| DLR-JAIPUR | 60.35 | 3 | 20.12 | 3.02 | 0 | 13 | 0 | 10.13 | **12** |
| DLR-CHENNAI | 91.23 | 2 | 27.37 | 3.04 | 0 | 34 | 0 | -3.59 | 0 |
| DLR-BLR | 89.47 | 3 | 29.82 | 4.47 | 0 | 20 | 12 | 2.30 | **12** |
| RWH-NORTH | 139.65 + 60.35 = 200.00 | 5 | 80.00 | 16.67 | 12 + 12 = 24 | 56 | 96 | -31.33 | 0 |
| RWH-SOUTH | 91.23 + 89.47 = 180.70 | 4 | 66.26 | 12.05 | 0 + 12 = 12 | 51 | 0 | 39.30 | **48** (4 boxes) |
| CWH-PUNE | 200.00 + 180.70 = 380.70 | 10 | 215.73 | 63.45 | 0 + 48 = 48 | 434 | 0 | -106.82 | 0 |

RWH-NORTH needs nothing because 96 filters are already on the way; the central warehouse has enough stock to
cover both regions, so no purchase order goes to the supplier this week.

### Supersession

When part A is replaced by part B (`parts.replaced_by`), Syncora follows the chain to the **current** part:

- A's sales history counts as B's history, so B gets a forecast from day one.
- A's stock on the shelf counts towards B (old filters can still be sold).
- A itself is no longer ordered - its rows carry the note *"Superseded by B - not ordered"*.

Scenario 4 creates `FLT-OIL-002` but forgets to set `FLT-OIL-001.replaced_by`, so the new part has no history,
a forecast of zero and no orders (`PLN-002`). The fix `LINK_SUPERSESSION` sets the link and re-runs planning.

## 2. Retail - the dealer view (`syncora/retail.py`)

### Days of cover and stock-out risk

```
days of cover = on hand / (monthly forecast / 30)
risk = HIGH       if days of cover < lead time               (runs out before a delivery can arrive)
       MEDIUM     if days of cover < lead time + 7 days      (runs out before the next weekly order arrives)
       LOW        otherwise
       NO DEMAND  if the forecast is 0
```

**Worked example - `DLR-DELHI`** (lead time 2 days, so HIGH < 2 and MEDIUM < 9):

| Part | On hand | Forecast / month | Days of cover | Risk |
|---|---|---|---|---|
| TYR-RR-001 rear tyre | 0 | 5.61 | 0.0 | HIGH |
| BKT-TTH-001 bucket tooth | 14 | 58.95 | 14 / 1.965 = 7.1 | MEDIUM |
| FLT-OIL-001 oil filter | 42 | 139.65 | 42 / 4.655 = 9.0 | LOW (just) |

### Dead stock

A part on the shelf with **no sale for 90+ days**, valued at cost in INR - money tied up that a transfer
could free.

| Dealer | Part | On hand | Last sale | Days since | Value at cost |
|---|---|---|---|---|---|
| DLR-BLR | PMP-HYD-001 hydraulic gear pump | 3 | 2026-04-09 | 236 | 3 x ₹93,483 = **₹2,80,449** |
| DLR-JAIPUR | TYR-RR-001 rear tyre | 8 | 2026-06-25 | 159 | 8 x ₹24,500 = **₹1,96,000** |

### Find stock at a nearby dealer

```
keep  = what that dealer needs for its own customers = ceil(cover demand + safety stock)
spare = on hand - keep  (never below 0)
```
Dealers with spare stock are listed nearest first (great-circle distance between the dealers' coordinates).

**Worked example** - Delhi has no rear tyres. Jaipur, **238 km** away, has 8 tyres and no demand for them
(keep 0), so all **8 are spare** - one transfer clears Jaipur's dead stock and fixes Delhi's stock-out.

## 3. Pricing (`syncora/fx.py`, `syncora/pricing.py`)

```
cost in INR   = supplier unit cost x latest exchange rate on or before the business date (INR = 1)
dealer price  = cost in INR x (1 + dealer margin of the part class)
list price    = dealer price x (1 + retail markup of the part class)
retail price  = list price, or for Consumable and Wear parts:
                max(dealer price, min(list price, cheapest competitor x (1 + 5%)))
```

| Part class | Dealer margin | Retail markup | Capped to competitor? |
|---|---|---|---|
| Consumable | 25% | 30% | yes, within 5% |
| Wear | 30% | 35% | yes, within 5% |
| Repair | 40% | 40% | no (no real price competition) |

**Worked examples** (rates on 2026-11-30: GBP 119.85, EUR 104.35)

| Part | Cost | Cost in INR | Dealer price | List price | Cheapest competitor x 1.05 | Retail price |
|---|---|---|---|---|---|---|
| FLT-OIL-001 (Consumable) | ₹380 | 380.00 | x1.25 = 475.00 | x1.30 = 617.50 | 579 x 1.05 = 607.95 | **607.95** (capped) |
| BKT-TTH-001 (Wear) | €28 | 2,921.80 | x1.30 = 3,798.34 | x1.35 = 5,127.76 | 4,650 x 1.05 = 4,882.50 | **4,882.50** (capped) |
| TYR-RR-001 (Wear) | ₹24,500 | 24,500.00 | 31,850.00 | 42,997.50 | 41,500 x 1.05 = 43,575.00 | **42,997.50** (already below) |
| PMP-HYD-001 (Repair) | £780 | 93,483.00 | x1.40 = 1,30,876.20 | x1.40 = 1,83,226.68 | - | **1,83,226.68** |

The floor `max(dealer price, ...)` makes sure the cap can never push the retail price below what the dealer pays.

**Missing rate:** if a supplier currency has no rate, the part gets status `ERROR` / `PRC-001` and is left out
of the ERP file - Syncora never guesses a rate.

### ERP price export

`data/outbound/erp_price_export.csv` (part, description, dealer and retail price, valid from, exported at) is
written to a temporary file and then renamed, so the ERP never reads a half-written file. The file is written
in ASCII because the customer's legacy ERP interface spec says "plain text" - the known limitation behind
scenario 6. The Price page compares Syncora's prices with the last exported file to show parts out of sync.

## 4. Nightly jobs, validation and logging (`syncora/jobs.py`)

| Step | Reads | Writes | Can log |
|---|---|---|---|
| `import_files` | `data/inbound/sales_*.csv`, `fx_rates_*.csv` | `sales`, `exchange_rates`; moves files to `inbound/archive/` | IMP-001..005 |
| `planning` | sales, stock, parts | `recommendations` | PLN-001..004 |
| `pricing` | parts, exchange rates, price rules, competitor prices | `price_list` | PRC-001, PRC-002 |
| `price_export` | price list | `data/outbound/erp_price_export.csv` | EXP-001 |

**Row validation** - a bad row is rejected (and counted in `rows_rejected`), the rest of the file still loads:

- sales: known part, known dealer, `qty` a positive whole number, valid date **before** the business date
- exchange rates: currency GBP or EUR, positive rate, date on or before the business date
- a file with missing columns is rejected as a whole (`IMP-001`)

**Error codes**

| Code | Meaning |
|---|---|
| IMP-001 | inbound file has missing or wrong columns - whole file rejected |
| IMP-002 | expected daily sales file not received - sales data is stale |
| IMP-003 | rows rejected by validation |
| IMP-004 | file repeats sales already loaded from another file (loaded anyway) |
| IMP-005 | unknown file type in the inbound folder |
| PLN-001 | forecast based on stale sales data |
| PLN-002 | active part has zero forecast at every dealer (check supersession) |
| PLN-003 | suggested order unusually large compared with the forecast (check pack size) |
| PLN-004 | total dealer forecast changed sharply versus the previous run |
| PRC-001 | exchange rate missing - part could not be priced |
| PRC-002 | exchange rate changed sharply versus the previous rate |
| EXP-001 | ERP price export failed - the ERP keeps the previous file |
| JOB-001 | unexpected job failure - traceback in the log details |

**Health checks** (`syncora/health.py`) and their thresholds:

| Check | Fails when | Code |
|---|---|---|
| No duplicate sales | the same (date, dealer, part) was loaded more than once | IMP-004 |
| Sales up to date | latest sale date < business date - 1 | IMP-002 |
| Order sizes plausible | a dealer order > 3x its monthly forecast | PLN-003 |
| Every active part has demand | an active part forecasts 0 at every dealer | PLN-002 |
| Exchange rates plausible | the latest rate moved > 10% from the previous one | PRC-002 |
| ERP prices in sync | the ERP file differs from the price list | EXP-001 |

Plus `PLN-004` in the planning job: total dealer forecast moved > 50% since the previous run.

## 5. Support tickets (`syncora/tickets.py`)

### Priority and SLA

| Priority | Meaning | First response | Resolution |
|---|---|---|---|
| P1 | wrong data live for dealers / the business cannot work, no workaround | 1 h | 8 h |
| P2 | a core feature is wrong for many parts or locations | 4 h | 24 h |
| P3 | one part, dealer or feature affected, or a workaround exists | 8 h | 72 h |
| P4 | question, how-to, enhancement | 24 h | 120 h |

- The **first-response clock** stops at the first reply sent to the customer; the **resolution clock** when the
  ticket is Resolved.
- A running clock is **AT RISK** when less than 25% of its time is left, **BREACHED** when past the deadline;
  a stopped clock is **MET** or **MISSED**.
- Changing the priority (triage) recalculates both deadlines from the creation time.
- The resolution clock **pauses while the ticket is "Waiting on customer"**; the waiting time is added to the deadline.

**Worked example - pause:** a P2 ticket raised at 09:00 is due at 09:00 the next day. At 10:00 support asks the
customer a question (Waiting on customer); the customer answers at 13:00. The 3 hours of waiting are added:
the resolution is now due at **12:00** the next day.

**Sample ticket TCK-1002** was raised at 18:30 as P2 (response due 22:30) and first answered at 09:10 the next
morning: response SLA **MISSED** - the trade-off of 24x7 SLAs without on-call cover.

### Status flow

```
New -> Investigating -> Waiting on customer -> Investigating -> ... -> Resolved -> Closed
                                       Resolved -> Investigating   (customer says it is not fixed)
```
Moving to *Waiting on customer* requires a reply saying what is needed; *Resolved* requires a resolution note;
*Closed* is final. A customer message on a waiting ticket moves it back to Investigating automatically. Every
change is stored in `ticket_events` - the audit trail behind the SLA numbers.

## 6. AI investigation (`syncora/ai/`, `syncora/fixes.py`)

| Agent | Input | Tools | Returns |
|---|---|---|---|
| Triage | ticket text | none | priority, feature, reason |
| Investigator | ticket + triage | `get_job_runs`, `query_logs`, `search_kb`, `get_master_data`, `run_select_sql` (all read-only) | summary, evidence with sources, affected items |
| RCA | ticket + evidence | none | root cause, CUSTOMER_DATA or PLATFORM_BUG + why, error code, generic symptoms, confidence |
| Resolver | ticket + root cause + evidence | none | fix from the catalogue + parameters, customer reply, reply template, prevention, bug report (bugs only) |

**Fix catalogue** - the only changes the support process can make:

| Fix | Parameters | What it does | Verified by |
|---|---|---|---|
| REMOVE_DUPLICATE_SALES | source_file | delete the rows of the file that repeats data loaded *earlier* | no duplicate sales |
| RELOAD_MISSING_SALES | - | the customer re-sends the missing file; the import loads it | sales up to date |
| CORRECT_PART_FIELD | part_id, field, value | correct one master data field (audited) | order sizes plausible, part priced |
| LINK_SUPERSESSION | old_part_id, new_part_id | set `replaced_by` | the new part has a forecast |
| REMOVE_FX_RATE | currency, rate_date | delete a wrong rate; pricing falls back to the previous one | rate plausible, ERP in sync |
| ESCALATE_TO_ENGINEERING | - | platform bug: bug report, no data change | - |
| NO_FIX_NEEDED | - | question or expected behaviour: reply only | - |

Every data fix re-runs the nightly job before verifying, and records `SUPPORT (<approver>)` in the master data audit trail.

## 7. Knowledge capture (`syncora/knowledge.py`)

After a human approves (and the fix is verified, or the bug escalated):

| Document | Where | Content |
|---|---|---|
| RCA report | `docs/rca/RCA-<date>-<ticket>.md` | impact, the customer's words, evidence with sources, root cause and type, fix and verification, reply sent, timeline, SLA result |
| Runbook | `docs/runbooks/<problem>.md` | symptoms, root cause, fix, prevention, diagnostic SQL, customer reply template, incident history |
| KB article | `kb_articles` "Known issue: ..." | the runbook, searchable by the investigator's `search_kb` |
| Bug report | `docs/bug_reports/BUG-<ticket>.md` | platform bugs only: steps to reproduce, expected/actual, evidence, suggested fix, workaround |

The runbook name comes from the approved fix (e.g. `wrong-pack-size.md`, `wrong-exchange-rate.md`,
`platform-bug-exp-001.md`), so a recurrence of the same problem **updates** the same runbook and adds a row to its
incident history instead of creating a new file. Runbooks are re-indexed into the knowledge base by `setup_db.py`,
so the knowledge survives a database rebuild.
