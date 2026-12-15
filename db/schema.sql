-- =====================================================================
-- Syncora database schema (SQLite)
-- Rebuilt from scratch by:  python scripts/setup_db.py
-- Dates are stored as ISO text: 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS'.
-- =====================================================================

-- ---------------------------------------------------------------------
-- MASTER DATA  (comes from the customer's ERP, e.g. SAP)
-- ---------------------------------------------------------------------

-- Who we buy parts from. Each supplier invoices in one currency.
CREATE TABLE suppliers (
    supplier_id  TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    country      TEXT NOT NULL,
    currency     TEXT NOT NULL CHECK (currency IN ('INR', 'GBP', 'EUR'))
);

-- The distribution network as a tree:
--   CWH-PUNE (central) -> RWH-NORTH / RWH-SOUTH (regional) -> dealers
-- parent_location = who this location orders from.
CREATE TABLE locations (
    location_id        TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    location_type      TEXT NOT NULL CHECK (location_type IN ('CENTRAL', 'REGIONAL', 'DEALER')),
    city               TEXT NOT NULL,
    parent_location    TEXT REFERENCES locations(location_id),
    transfer_lead_days INTEGER,          -- days to receive stock from the parent (NULL for central: it uses the supplier lead time)
    latitude           REAL,             -- used by "find a nearby dealer"
    longitude          REAL
);

-- The parts catalogue.
CREATE TABLE parts (
    part_id         TEXT PRIMARY KEY,
    description     TEXT NOT NULL,
    part_class      TEXT NOT NULL,                          -- Consumable / Wear / Repair -> drives price rules
    pack_size       INTEGER NOT NULL CHECK (pack_size > 0), -- orders are rounded UP to a multiple of this
    lead_time_days  INTEGER NOT NULL,                       -- supplier -> central warehouse
    unit_cost       REAL NOT NULL,                          -- in the supplier's currency
    currency        TEXT NOT NULL,
    supplier_id     TEXT NOT NULL REFERENCES suppliers(supplier_id),
    replaced_by     TEXT REFERENCES parts(part_id)          -- supersession: old part -> new part
);

-- Current stock snapshot per part per location.
CREATE TABLE stock (
    part_id      TEXT NOT NULL REFERENCES parts(part_id),
    location_id  TEXT NOT NULL REFERENCES locations(location_id),
    on_hand      INTEGER NOT NULL DEFAULT 0,   -- physically on the shelf
    on_order     INTEGER NOT NULL DEFAULT 0,   -- ordered, not yet received
    PRIMARY KEY (part_id, location_id)
);

-- Audit trail of master data changes (like SAP "change documents").
-- "What changed recently?" is one of the first questions in any investigation.
CREATE TABLE master_data_changes (
    change_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at  TEXT NOT NULL,
    table_name  TEXT NOT NULL,
    record_id   TEXT NOT NULL,      -- e.g. the part_id
    field       TEXT NOT NULL,      -- e.g. pack_size ('*' = record created)
    old_value   TEXT,
    new_value   TEXT,
    changed_by  TEXT NOT NULL       -- user or interface that made the change
);

-- ---------------------------------------------------------------------
-- TRANSACTIONS
-- ---------------------------------------------------------------------

-- Daily dealer sales to end customers (one row per day / dealer / part).
-- NOTE: there is deliberately no UNIQUE constraint on (sale_date, location_id, part_id).
-- That is the platform weakness behind failure scenario 1 (duplicate file).
CREATE TABLE sales (
    sale_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    sale_date    TEXT NOT NULL,
    location_id  TEXT NOT NULL REFERENCES locations(location_id),
    part_id      TEXT NOT NULL REFERENCES parts(part_id),
    qty          INTEGER NOT NULL,
    source_file  TEXT,          -- which inbound file the row came from (great for troubleshooting)
    loaded_at    TEXT
);
CREATE INDEX idx_sales_part_loc_date ON sales (part_id, location_id, sale_date);

-- ---------------------------------------------------------------------
-- PRICING INPUTS
-- ---------------------------------------------------------------------

-- Margin rules per part class.
CREATE TABLE price_rules (
    part_class                TEXT PRIMARY KEY,
    dealer_margin_pct         REAL NOT NULL,       -- dealer price = cost_inr * (1 + margin)
    retail_markup_pct         REAL NOT NULL,       -- retail price = dealer price * (1 + markup)
    cap_to_competitor         INTEGER NOT NULL DEFAULT 0,  -- 1 = common part, keep retail near competitor price
    competitor_tolerance_pct  REAL NOT NULL DEFAULT 0      -- how far above the cheapest competitor we may go
);

-- Prices seen at competitors (market intelligence).
CREATE TABLE competitor_prices (
    part_id        TEXT NOT NULL REFERENCES parts(part_id),
    competitor     TEXT NOT NULL,
    price_inr      REAL NOT NULL,
    observed_date  TEXT NOT NULL,
    PRIMARY KEY (part_id, competitor, observed_date)
);

-- How many INR one unit of a foreign currency buys on a given date.
CREATE TABLE exchange_rates (
    rate_date     TEXT NOT NULL,
    currency      TEXT NOT NULL,
    inr_per_unit  REAL NOT NULL,
    source_file   TEXT,
    PRIMARY KEY (rate_date, currency)
);

-- ---------------------------------------------------------------------
-- PLANNING OUTPUT  (rewritten by every planning run)
-- ---------------------------------------------------------------------

-- Forecast + suggested order per part per location, with every intermediate
-- number stored so a support engineer can explain any suggestion line by line.
CREATE TABLE recommendations (
    part_id             TEXT NOT NULL,
    location_id         TEXT NOT NULL,
    location_type       TEXT NOT NULL,
    order_from          TEXT,            -- parent location, or supplier_id for the central warehouse
    business_date       TEXT NOT NULL,
    data_as_of          TEXT,            -- latest sales date the forecast used (staleness check)
    avg_monthly_sales   REAL,            -- 3-month moving average (dealers only)
    seasonality_factor  REAL,            -- dealers only
    monthly_forecast    REAL NOT NULL,   -- units per month
    lead_time_days      INTEGER,
    cover_demand        REAL,            -- demand over lead time + review period
    safety_stock        REAL,
    child_orders        INTEGER,         -- orders placed on this location by its children right now
    on_hand             INTEGER,
    on_order            INTEGER,
    net_need            REAL,            -- before rounding; can be negative
    pack_size           INTEGER,
    suggested_qty       INTEGER NOT NULL,
    note                TEXT,
    run_id              INTEGER,         -- job_runs.run_id that produced it (NULL when run by hand)
    created_at          TEXT NOT NULL,
    PRIMARY KEY (part_id, location_id)
);

-- ---------------------------------------------------------------------
-- PRICING OUTPUT  (rewritten by every pricing run)
-- ---------------------------------------------------------------------

-- Dealer and retail price per part, with every step of the calculation kept.
CREATE TABLE price_list (
    part_id            TEXT PRIMARY KEY,
    description        TEXT,
    part_class         TEXT,
    unit_cost          REAL,              -- supplier price in its own currency
    currency           TEXT,
    fx_rate            REAL,              -- INR per unit of that currency (1.0 for INR)
    cost_inr           REAL,
    dealer_margin_pct  REAL,
    dealer_price       REAL,              -- cost_inr x (1 + margin)
    retail_markup_pct  REAL,
    list_price         REAL,              -- dealer_price x (1 + markup), before the competitor cap
    competitor_price   REAL,              -- cheapest competitor (NULL if none / not tracked)
    retail_price       REAL,              -- what the end customer pays
    capped             INTEGER,           -- 1 = competitor cap lowered the retail price
    status             TEXT NOT NULL,     -- OK / ERROR
    error_code         TEXT,              -- e.g. PRC-001 when the exchange rate is missing
    business_date      TEXT,
    run_id             INTEGER,
    calculated_at      TEXT NOT NULL
);

-- ---------------------------------------------------------------------
-- OPERATIONS: jobs and logs
-- ---------------------------------------------------------------------

-- One row per job execution (import, planning, pricing, export, nightly).
CREATE TABLE job_runs (
    run_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name       TEXT NOT NULL,
    business_date  TEXT,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    status         TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'WARNING', 'FAILED')),
    rows_read      INTEGER DEFAULT 0,
    rows_loaded    INTEGER DEFAULT 0,
    rows_rejected  INTEGER DEFAULT 0,
    error_code     TEXT,                -- e.g. IMP-002 (see syncora/errors.py)
    message        TEXT
);

-- Application log lines. Every job step writes here.
CREATE TABLE app_logs (
    log_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at   TEXT NOT NULL,
    run_id      INTEGER REFERENCES job_runs(run_id),
    job_name    TEXT,
    level       TEXT NOT NULL CHECK (level IN ('INFO', 'WARN', 'ERROR')),
    error_code  TEXT,
    message     TEXT NOT NULL,
    details     TEXT                    -- optional JSON with extra context
);
CREATE INDEX idx_app_logs_time ON app_logs (logged_at);

-- ---------------------------------------------------------------------
-- SUPPORT: tickets and knowledge base
-- ---------------------------------------------------------------------

-- Customer support tickets.
-- Status flow: New -> Investigating -> Waiting on customer -> Resolved -> Closed
-- (rules and SLA clocks live in syncora/tickets.py)
CREATE TABLE tickets (
    ticket_id          TEXT PRIMARY KEY,        -- e.g. TCK-1001
    created_at         TEXT NOT NULL,
    customer           TEXT NOT NULL,           -- the company that raised it
    reporter           TEXT,                    -- the person who raised it
    subject            TEXT NOT NULL,
    description        TEXT NOT NULL,
    feature            TEXT,                    -- Inventory / Retail / Price / Platform (set by triage)
    priority           TEXT NOT NULL DEFAULT 'P3' CHECK (priority IN ('P1', 'P2', 'P3', 'P4')),
    status             TEXT NOT NULL DEFAULT 'New'
                       CHECK (status IN ('New', 'Investigating', 'Waiting on customer', 'Resolved', 'Closed')),
    scenario_id        INTEGER,                 -- demo only: which failure scenario created it (hidden from the AI)
    response_due       TEXT NOT NULL,           -- SLA: first response deadline
    resolution_due     TEXT NOT NULL,           -- SLA: resolution deadline (moves out while paused)
    first_response_at  TEXT,                    -- first reply sent to the customer
    waiting_since      TEXT,                    -- set while "Waiting on customer" (resolution clock paused)
    paused_minutes     INTEGER NOT NULL DEFAULT 0,  -- total time spent waiting on the customer
    resolved_at        TEXT,
    closed_at          TEXT,
    root_cause_type    TEXT,                    -- CUSTOMER_DATA / PLATFORM_BUG / QUESTION
    resolution_note    TEXT
);

-- Everything that happens to a ticket, in order: the audit trail behind the SLA numbers.
CREATE TABLE ticket_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id   TEXT NOT NULL REFERENCES tickets (ticket_id),
    at          TEXT NOT NULL,
    author      TEXT NOT NULL,                  -- reporter name, "Support", "System" ...
    kind        TEXT NOT NULL
                CHECK (kind IN ('CREATED', 'TRIAGE', 'STATUS', 'REPLY', 'CUSTOMER', 'NOTE')),
                -- REPLY = message to the customer, CUSTOMER = message from them, NOTE = internal only
    body        TEXT NOT NULL
);
CREATE INDEX idx_ticket_events_ticket ON ticket_events (ticket_id, event_id);

-- One AI investigation of a ticket: what each agent concluded, every tool call it made,
-- the proposed fix, and the human decision. The AI tools cannot read this table.
CREATE TABLE investigations (
    investigation_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id         TEXT NOT NULL REFERENCES tickets (ticket_id),
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL
                      CHECK (status IN ('RUNNING', 'AWAITING_APPROVAL', 'REJECTED', 'RESOLVED',
                                        'ESCALATED', 'VERIFY_FAILED', 'FAILED')),
    model             TEXT,
    triage            TEXT,     -- JSON output of each agent ...
    findings          TEXT,
    root_cause        TEXT,
    proposal          TEXT,
    fix_preview       TEXT,     -- exactly what the fix would change - written by Python, not the AI
    steps             TEXT,     -- JSON list of every agent step and tool call (shown in the UI)
    tokens_used       INTEGER,
    decided_by        TEXT,     -- the human who approved or rejected
    decided_at        TEXT,
    decision_note     TEXT,
    verification      TEXT,     -- JSON: health checks after the fix was applied
    error             TEXT
);

-- Knowledge base: manual how-to articles + articles written automatically after an RCA.
CREATE TABLE kb_articles (
    article_id  TEXT PRIMARY KEY,               -- e.g. KB-0001
    title       TEXT NOT NULL,
    feature     TEXT,                           -- Inventory / Retail / Price / Platform
    tags        TEXT,                           -- comma-separated keywords used by search
    body        TEXT NOT NULL,                  -- markdown
    source      TEXT NOT NULL DEFAULT 'manual', -- manual / rca
    created_at  TEXT NOT NULL,
    updated_at  TEXT
);
