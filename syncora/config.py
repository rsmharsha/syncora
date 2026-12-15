"""Central settings for Syncora.

Every path, date and business constant lives here so there is exactly one
place to look when someone asks "where does this number come from?".
"""
import os
from datetime import date
from pathlib import Path

# ---------------------------------------------------------------- paths
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.getenv("SYNCORA_DB", ROOT / "db" / "syncora.db"))   # SYNCORA_DB=... points the app at another DB
SCHEMA_PATH = ROOT / "db" / "schema.sql"

SEED_DIR = ROOT / "data" / "seed"              # master data + history loaded by setup_db.py
SEED_INBOUND_DIR = SEED_DIR / "inbound"        # files "SAP drops tonight" (copied to INBOUND_DIR on setup)
INBOUND_DIR = ROOT / "data" / "inbound"        # where the nightly import job looks for files
ARCHIVE_DIR = INBOUND_DIR / "archive"          # processed files are moved here
OUTBOUND_DIR = ROOT / "data" / "outbound"      # files we send to the customer's ERP
SAP_OUTBOX_DIR = ROOT / "data" / "sap_outbox"  # simulation only: files the customer's SAP has NOT sent yet
BUG_REPORT_DIR = ROOT / "docs" / "bug_reports"  # engineering bug reports written after an approved escalation
RCA_DIR = ROOT / "docs" / "rca"                # RCA reports written after an approved investigation
RUNBOOK_DIR = ROOT / "docs" / "runbooks"       # one runbook per kind of problem, updated on every recurrence

# ---------------------------------------------------------------- simulated clock
# Syncora runs on a fixed "business date" so demos, tests and docs always
# show the same numbers. The nightly job for 2026-12-01 processes sales up to
# and including 2026-11-30 (yesterday).
BUSINESS_DATE = date(2026, 12, 1)

# ---------------------------------------------------------------- network
DEALERS = ["DLR-DELHI", "DLR-JAIPUR", "DLR-CHENNAI", "DLR-BLR"]

# Seasonal demand index per calendar month (1.0 = a normal month).
# Construction slows down in the Indian monsoon (Jun-Sep), so parts demand dips.
SEASONALITY = {
    1: 1.00, 2: 1.05, 3: 1.15, 4: 1.15, 5: 1.10, 6: 0.75,
    7: 0.60, 8: 0.60, 9: 0.75, 10: 1.00, 11: 1.10, 12: 1.00,
}

# ---------------------------------------------------------------- inventory planning
FORECAST_MONTHS = 3        # moving average over the last 3 full calendar months
REVIEW_PERIOD_DAYS = 7     # every location places orders once a week
SAFETY_FACTOR = 0.5        # safety stock = 50% of the demand expected during the lead time

# ---------------------------------------------------------------- retail (dealer view)
DEAD_STOCK_DAYS = 90       # stock with no sale for this many days counts as dead stock

# ---------------------------------------------------------------- pricing / ERP export
ERP_EXPORT_FILE = "erp_price_export.csv"   # written to OUTBOUND_DIR, picked up by the customer's ERP
# The customer's legacy ERP interface spec says "plain ASCII text". Known limitation:
# the export does not transliterate non-ASCII characters (see failure scenario 6).
ERP_EXPORT_ENCODING = "ascii"

# ---------------------------------------------------------------- data health check thresholds
BIG_ORDER_FACTOR = 3          # a dealer order > 3x its monthly forecast is suspicious (PLN-003)
FX_JUMP_LIMIT = 0.10          # an exchange rate moving > 10% from the previous rate is suspicious (PRC-002)
FORECAST_JUMP_LIMIT = 0.50    # total dealer forecast moving > 50% between runs is suspicious (PLN-004)

# ---------------------------------------------------------------- support tickets
CUSTOMER = "Vindhya Earthmovers Ltd"   # fictional OEM whose aftermarket team (and dealers) use Syncora

# SLA per priority: (first response, resolution) in hours.
# Simplification: calendar hours, 24x7. The resolution clock pauses while a
# ticket is "Waiting on customer" (see syncora/tickets.py).
SLA_HOURS = {
    "P1": (1, 8),       # critical: wrong data live for dealers, no workaround
    "P2": (4, 24),      # high: core feature wrong for many parts / locations
    "P3": (8, 72),      # medium: one part or dealer, or a workaround exists
    "P4": (24, 120),    # low: question, how-to, enhancement
}
SLA_AT_RISK = 0.25      # an open clock is "AT RISK" when less than 25% of its time is left

# ---------------------------------------------------------------- AI investigation
# The model comes from OPENAI_MODEL in .env; if it is not set the Agents SDK default is used.
AI_MAX_TOOL_TURNS = 20     # investigator: max model turns (each turn may call tools)
AI_SQL_MAX_ROWS = 50       # run_select_sql returns at most this many rows
AI_SQL_TIMEOUT_SEC = 5     # ... and is interrupted after this many seconds
