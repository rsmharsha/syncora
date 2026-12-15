# Database

One SQLite file, `db/syncora.db`, built from `db/schema.sql` and `data/seed/` by `python scripts/setup_db.py`
(safe to run any time - it drops and re-creates every table). 17 tables in five groups.

```mermaid
erDiagram
    suppliers ||--o{ parts : supplies
    parts ||--o| parts : "replaced_by"
    locations ||--o{ locations : "parent_location"
    parts ||--o{ stock : "held as"
    locations ||--o{ stock : holds
    parts ||--o{ sales : "sold as"
    locations ||--o{ sales : sells
    parts ||--o{ competitor_prices : "compared in"
    parts ||--o{ recommendations : "planned per location"
    parts ||--|| price_list : "priced"
    price_rules ||--o{ parts : "by part_class"
    exchange_rates }o--o{ parts : "by currency"
    job_runs ||--o{ app_logs : logs
    tickets ||--o{ ticket_events : history
    tickets ||--o{ investigations : "investigated by"
```

## Master data (from the customer's SAP)

| Table | Rows | Key | What it holds |
|---|---|---|---|
| `suppliers` | 4 | supplier_id | name, country, billing currency (INR / GBP / EUR) |
| `locations` | 7 | location_id | CENTRAL / REGIONAL / DEALER, city, `parent_location` (who supplies it), `transfer_lead_days`, coordinates |
| `parts` | 8 | part_id | description, `part_class` (Consumable / Wear / Repair), `pack_size`, supplier `lead_time_days`, `unit_cost` + currency, `replaced_by` (supersession) |
| `price_rules` | 3 | part_class | dealer margin %, retail markup %, whether to cap to the competitor and the tolerance |
| `competitor_prices` | 10 | part, competitor, date | observed competitor prices in INR |
| `master_data_changes` | - | change_id | audit trail: who changed which field of which record, from what, to what, when (`*` = record created) |

## Transactions (imported nightly)

| Table | Key | What it holds | Notes |
|---|---|---|---|
| `sales` | sale_id | one row per dealer, part and day: `qty`, `source_file`, `loaded_at` | 4,993 seed rows (2025-12-01 to 2026-11-30). **No unique constraint on purpose** - the import must *detect* duplicates (IMP-004), which is scenario 1. `source_file` is the lineage that lets support back out one bad file. |
| `exchange_rates` | rate_date, currency | INR per GBP / EUR, `source_file` | monthly seed rates + the daily file; pricing uses the latest rate on or before the business date |
| `stock` | part, location | `on_hand`, `on_order` | snapshot used by planning and the dealer view |

## Outputs of the nightly job

| Table | Key | Written by | What it holds |
|---|---|---|---|
| `recommendations` | part, location | planning | one row per part and location: average sales, seasonality, forecast, lead time, cover demand, safety stock, children's orders, on hand / on order, net need, pack size, **suggested_qty**, `order_from`, note (e.g. superseded) |
| `price_list` | part_id | pricing | the whole calculation: cost, FX rate, cost in INR, margin, dealer price, markup, list price, competitor price, retail price, `capped`, `status` OK / ERROR + `error_code` |

## Operations

| Table | Key | What it holds |
|---|---|---|
| `job_runs` | run_id | one row per job run: job name, business date, start / finish, status RUNNING / SUCCESS / WARNING / FAILED, rows read / loaded / rejected, first error code, message |
| `app_logs` | log_id | detailed log lines: time, run_id, job, level INFO / WARN / ERROR, `error_code`, message, `details` (JSON - e.g. example rejected rows or a traceback) |

## Support

| Table | Key | What it holds |
|---|---|---|
| `tickets` | ticket_id (TCK-1001...) | customer, reporter, subject, description, feature, priority, status, SLA deadlines (`response_due`, `resolution_due`), `first_response_at`, `waiting_since` + `paused_minutes` (SLA pause), resolved / closed times, `root_cause_type`, resolution note. `scenario_id` links demo tickets to their scenario and is **hidden from the AI**. |
| `ticket_events` | event_id | everything that happened to a ticket: CREATED, TRIAGE, STATUS, REPLY (to the customer), CUSTOMER (from the customer), NOTE (internal) |
| `investigations` | investigation_id | one AI run: each agent's JSON answer, every tool call and result (`steps`), the platform's `fix_preview`, tokens used, the human decision (`decided_by`, `decided_at`, `decision_note`) and the `verification` result incl. the documents written |
| `kb_articles` | article_id (KB-0001...) | title, feature, tags, markdown body, `source` manual / rca |

The AI's `run_select_sql` tool can read every table **except** `tickets`, `ticket_events` and `investigations`.

## A support engineer's SQL cheat sheet

**What happened last night?**
```sql
SELECT run_id, job_name, status, rows_read, rows_loaded, rows_rejected, error_code, message
FROM job_runs ORDER BY run_id DESC LIMIT 10;

SELECT logged_at, job_name, level, error_code, message
FROM app_logs WHERE level IN ('WARN', 'ERROR') ORDER BY log_id DESC LIMIT 20;
```

**Was any file loaded twice?** (scenario 1)
```sql
SELECT source_file, COUNT(*) AS rows, MIN(sale_date) AS first_day, MAX(sale_date) AS last_day, MIN(loaded_at) AS loaded
FROM sales GROUP BY source_file ORDER BY loaded DESC LIMIT 10;

SELECT sale_date, location_id, part_id, COUNT(*) AS copies, GROUP_CONCAT(source_file, ' | ') AS files
FROM sales GROUP BY sale_date, location_id, part_id HAVING COUNT(*) > 1 LIMIT 20;
```

**Is the sales data up to date?** (scenario 2)
```sql
SELECT MAX(sale_date) AS latest_sale FROM sales;          -- should be the day before the business date
```

**Who changed master data, and when?** (scenarios 3, 4, 6)
```sql
SELECT changed_at, record_id, field, old_value, new_value, changed_by
FROM master_data_changes ORDER BY change_id DESC LIMIT 20;
```

**Orders far bigger than demand?** (scenario 3)
```sql
SELECT part_id, location_id, monthly_forecast, pack_size, suggested_qty
FROM recommendations
WHERE location_type = 'DEALER' AND suggested_qty > 3 * MAX(monthly_forecast, 1);
```

**Active parts with no demand anywhere?** (scenario 4)
```sql
SELECT part_id, SUM(monthly_forecast) AS total_forecast
FROM recommendations WHERE location_type = 'DEALER' AND note IS NULL
GROUP BY part_id HAVING SUM(monthly_forecast) = 0;

SELECT part_id, description, replaced_by FROM parts WHERE part_id LIKE 'FLT-OIL%';
```

**Did an exchange rate jump?** (scenario 5)
```sql
SELECT rate_date, currency, inr_per_unit, source_file
FROM exchange_rates WHERE currency = 'GBP' ORDER BY rate_date DESC LIMIT 3;

SELECT part_id, currency, fx_rate, cost_inr, retail_price, status FROM price_list WHERE currency = 'GBP';
```

**Did the ERP export fail?** (scenario 6)
```sql
SELECT logged_at, message, details FROM app_logs WHERE error_code = 'EXP-001' ORDER BY log_id DESC LIMIT 1;
```
