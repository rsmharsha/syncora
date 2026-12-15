"""Failure scenarios: break Syncora on purpose, then put it back.

Each scenario simulates a real problem a support engineer would face.
inject() changes the data the way the real-world event would, then runs the
nightly job - so the symptoms appear in job_runs, app_logs and the outputs,
just like the customer would experience it the next morning.
reset() rewinds the change and re-runs the nightly job.
Injecting a scenario also raises the customer's support ticket (sample_tickets.py);
resetting it by hand withdraws that ticket.

 #  Scenario                              Area       What the customer sees
 1  Duplicate sales file                  Inventory  forecast and orders double
 2  Missing sales file                    Inventory  stale forecast, yesterday's sales missing
 3  Wrong pack size in master data        Retail     huge suggested order
 4  Part superseded, history not linked   Retail     new part forecasts zero
 5  Wrong exchange rate                   Price      absurd prices for one supplier's parts
 6  Price export job failed               Price      ERP still shows the old price

Command line:  python scripts/scenario.py --help
"""
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable

import pandas as pd

from syncora import config, health, tickets
from syncora.db import connect, query_df
from syncora.inventory import forecast_months
from syncora.jobs import run_nightly
from syncora.masterdata import record_change, update_part
from syncora.sample_tickets import SCENARIO_TICKETS

YESTERDAY = (config.BUSINESS_DATE - timedelta(days=1)).isoformat()
WINDOW_START = forecast_months(config.BUSINESS_DATE)[0].start_time.date().isoformat()
RESEND_FILE = f"sales_{WINDOW_START}_to_{YESTERDAY}_resend.csv"   # scenario 1
FX_FILE = f"fx_rates_{config.BUSINESS_DATE}.csv"                   # scenario 5
NEW_PART = "FLT-OIL-002"                                           # scenario 4
OLD_PART = "FLT-OIL-001"
SAP = "SAP_MM_INTERFACE"   # master data changes arrive through the customer's SAP material-master interface


def _seed_value(part_id: str, field: str):
    """The original (correct) value from the seed master data - used by resets."""
    parts = pd.read_csv(config.SEED_DIR / "parts.csv").set_index("part_id")
    value = parts.loc[part_id, field]
    return value.item() if hasattr(value, "item") else value


def _forget_changes(conn, record_id: str, fields: list[str]) -> None:
    """Resets rewind history: remove the audit rows the scenario (and any fix) created."""
    marks = ",".join("?" * len(fields))
    conn.execute(f"DELETE FROM master_data_changes WHERE record_id = ? AND field IN ({marks})",
                 (record_id, *fields))


# =================================================================== 1. duplicate sales file

def inject_duplicate_file() -> str:
    rows = query_df("SELECT sale_date, location_id, part_id, qty FROM sales WHERE sale_date BETWEEN ? AND ?",
                    (WINDOW_START, YESTERDAY))
    rows.to_csv(config.INBOUND_DIR / RESEND_FILE, index=False)
    run_nightly()
    return (f"SAP re-sent {len(rows):,} rows of sales ({WINDOW_START} to {YESTERDAY}) as {RESEND_FILE}. "
            f"The nightly import loaded them on top of the existing data.")


def reset_duplicate_file() -> str:
    with connect() as conn:
        conn.execute("DELETE FROM sales WHERE source_file = ?", (RESEND_FILE,))
    (config.INBOUND_DIR / RESEND_FILE).unlink(missing_ok=True)
    run_nightly()
    return "Duplicate rows removed and planning re-run."


# =================================================================== 2. missing sales file

def inject_missing_file() -> str:
    rows = query_df("SELECT sale_date, location_id, part_id, qty FROM sales WHERE sale_date = ?", (YESTERDAY,))
    config.SAP_OUTBOX_DIR.mkdir(parents=True, exist_ok=True)
    rows.to_csv(config.SAP_OUTBOX_DIR / f"sales_{YESTERDAY}.csv", index=False)   # stuck in SAP, never sent
    with connect() as conn:
        conn.execute("DELETE FROM sales WHERE sale_date = ?", (YESTERDAY,))
    run_nightly()
    return f"SAP never sent sales_{YESTERDAY}.csv ({len(rows)} rows, incl. a 60-unit fleet order in Delhi)."


def deliver_sap_outbox() -> list[str]:
    """Simulates the customer re-sending the files stuck in SAP: move them to the inbound folder."""
    files = sorted(config.SAP_OUTBOX_DIR.glob("*.csv")) if config.SAP_OUTBOX_DIR.exists() else []
    config.INBOUND_DIR.mkdir(parents=True, exist_ok=True)
    for f in files:
        f.replace(config.INBOUND_DIR / f.name)
    return [f.name for f in files]


def resend_missing_files() -> str:
    """Reset for scenario 2 (also what the approved fix does): re-send the files, run the nightly job."""
    names = deliver_sap_outbox()
    run_nightly()
    return f"Re-sent {len(names)} file(s): {', '.join(names) or 'none'}."


# =================================================================== 3. wrong pack size

def inject_wrong_pack_size() -> str:
    update_part("BKT-TTH-001", "pack_size", 500, changed_by=SAP)
    run_nightly()
    return "BKT-TTH-001 pack size changed from 5 to 500 in SAP (someone typed the pallet quantity)."


def reset_wrong_pack_size() -> str:
    with connect() as conn:
        conn.execute("UPDATE parts SET pack_size = ? WHERE part_id = 'BKT-TTH-001'",
                     (_seed_value("BKT-TTH-001", "pack_size"),))
        _forget_changes(conn, "BKT-TTH-001", ["pack_size"])
    run_nightly()
    return "Pack size restored to 5."


# =================================================================== 4. supersession without history

def inject_supersession() -> str:
    with connect() as conn:
        conn.execute(
            "INSERT INTO parts (part_id, description, part_class, pack_size, lead_time_days, unit_cost, "
            "currency, supplier_id, replaced_by) VALUES (?, 'Engine oil filter (improved media)', "
            "'Consumable', 12, 10, 395, 'INR', 'SUP-IN-01', NULL)", (NEW_PART,))
        locations = [r[0] for r in conn.execute("SELECT location_id FROM locations")]
        conn.executemany("INSERT INTO stock (part_id, location_id, on_hand, on_order) VALUES (?, ?, 0, 0)",
                         [(NEW_PART, loc) for loc in locations])
        record_change(conn, "parts", NEW_PART, "*", None, "created", SAP)
        # The mistake: nobody set FLT-OIL-001.replaced_by = FLT-OIL-002, so history is not carried over.
    run_nightly()
    return f"New part {NEW_PART} created to replace {OLD_PART}, but the replaced_by link was never set."


def reset_supersession() -> str:
    with connect() as conn:
        conn.execute("UPDATE parts SET replaced_by = NULL WHERE replaced_by = ?", (NEW_PART,))
        for table in ["recommendations", "price_list", "stock"]:
            conn.execute(f"DELETE FROM {table} WHERE part_id = ?", (NEW_PART,))
        conn.execute("DELETE FROM parts WHERE part_id = ?", (NEW_PART,))
        _forget_changes(conn, NEW_PART, ["*"])
        _forget_changes(conn, OLD_PART, ["replaced_by"])
    run_nightly()
    return f"{NEW_PART} removed."


# =================================================================== 5. wrong exchange rate

def inject_wrong_fx_rate() -> str:
    # The treasury team typed 1.1985 instead of 119.85 (decimal point slipped two places).
    (config.INBOUND_DIR / FX_FILE).write_text(
        f"rate_date,currency,inr_per_unit\n{config.BUSINESS_DATE},GBP,1.1985\n{config.BUSINESS_DATE},EUR,104.40\n")
    run_nightly()
    return f"{FX_FILE} arrived with GBP = 1.1985 instead of ~119.85."


def reset_wrong_fx_rate() -> str:
    with connect() as conn:
        conn.execute("DELETE FROM exchange_rates WHERE rate_date = ?", (config.BUSINESS_DATE.isoformat(),))
    (config.INBOUND_DIR / FX_FILE).unlink(missing_ok=True)
    run_nightly()
    return f"Rates dated {config.BUSINESS_DATE} removed; prices recalculated and re-exported."


# =================================================================== 6. price export failure (platform bug)

def inject_export_failure() -> str:
    # Both changes are perfectly valid customer data. The export job cannot write the
    # non-ASCII character 'Ø' (see config.ERP_EXPORT_ENCODING) - that is the platform bug.
    update_part("SEL-KIT-001", "unit_cost", 21.0, changed_by=SAP)
    update_part("SEL-KIT-001", "description", "Hydraulic cylinder seal kit Ø50", changed_by=SAP)
    run_nightly()
    return "SEL-KIT-001 cost raised 18 -> 21 GBP and description now contains 'Ø'; the ERP export crashes."


def reset_export_failure() -> str:
    with connect() as conn:
        conn.execute("UPDATE parts SET unit_cost = ?, description = ? WHERE part_id = 'SEL-KIT-001'",
                     (_seed_value("SEL-KIT-001", "unit_cost"), _seed_value("SEL-KIT-001", "description")))
        _forget_changes(conn, "SEL-KIT-001", ["unit_cost", "description"])
    run_nightly()
    return "Seal kit cost and description restored; export re-run."


# =================================================================== registry

@dataclass(frozen=True)
class Scenario:
    id: int
    title: str
    feature: str                       # Inventory / Retail / Price
    what_happens: str                  # the simulated real-world event
    symptom: str                       # what the customer notices
    root_cause_type: str               # answer key: CUSTOMER_DATA or PLATFORM_BUG (never shown to the AI)
    inject: Callable[[], str]
    reset: Callable[[], str]
    is_active: Callable[[], bool]      # is the symptom present right now? (shared health checks)


SCENARIOS = {s.id: s for s in [
    Scenario(1, "Duplicate sales file", "Inventory",
             "SAP re-sends 3 months of sales; the import loads them again",
             "Forecasts and suggested orders double overnight",
             "CUSTOMER_DATA", inject_duplicate_file, reset_duplicate_file,
             lambda: not health.duplicate_sales().empty),
    Scenario(2, "Missing sales file", "Inventory",
             "Yesterday's sales file never arrives from SAP",
             "Forecast is stale; yesterday's sales (incl. a fleet order) are missing",
             "CUSTOMER_DATA", inject_missing_file, resend_missing_files,
             lambda: health.sales_freshness()["stale"]),
    Scenario(3, "Wrong pack size", "Retail",
             "Bucket tooth pack size changed from 5 to 500 in master data",
             "Dealers are told to order 500 bucket teeth",
             "CUSTOMER_DATA", inject_wrong_pack_size, reset_wrong_pack_size,
             lambda: not health.oversized_orders().empty),
    Scenario(4, "Supersession without history", "Retail",
             "New oil filter FLT-OIL-002 replaces FLT-OIL-001 but the link is missing",
             "New part has zero forecast and no suggested orders",
             "CUSTOMER_DATA", inject_supersession, reset_supersession,
             lambda: bool(health.zero_forecast_parts())),
    Scenario(5, "Wrong exchange rate", "Price",
             "GBP rate arrives as 1.1985 instead of 119.85",
             "UK-sourced parts priced ~100x too cheap",
             "CUSTOMER_DATA", inject_wrong_fx_rate, reset_wrong_fx_rate,
             lambda: not health.fx_jumps().empty),
    Scenario(6, "Price export failed", "Price",
             "Seal kit cost rises and its description gets an 'Ø'; the ERP export crashes",
             "ERP still shows the old price",
             "PLATFORM_BUG", inject_export_failure, reset_export_failure,
             lambda: health.erp_out_of_sync() > 0),
]}


def status() -> pd.DataFrame:
    """One row per scenario with whether its symptom is currently present."""
    return pd.DataFrame([{"id": s.id, "scenario": s.title, "area": s.feature, "active": s.is_active(),
                          "what_happens": s.what_happens} for s in SCENARIOS.values()])


def inject(scenario_id: int) -> str:
    """Break it, then the customer notices and raises a ticket."""
    s = SCENARIOS[scenario_id]
    if s.is_active():
        return f"Scenario {s.id} ({s.title}) is already active."
    message = s.inject()
    ticket = SCENARIO_TICKETS[s.id]
    ticket_id = tickets.create_ticket(**ticket, scenario_id=s.id)
    return f"{message}\nCustomer raised {ticket_id} [{ticket['priority']}]: {ticket['subject']}"


def reset(scenario_id: int) -> str:
    s = SCENARIOS[scenario_id]
    if not s.is_active():
        return f"Scenario {s.id} ({s.title}) is not active - nothing to reset."
    message = s.reset()
    withdrawn = tickets.withdraw_scenario_tickets(s.id)
    return message + (f" Withdrew ticket(s) {', '.join(withdrawn)}." if withdrawn else "")


def reset_all() -> list[str]:
    return [reset(s.id) for s in SCENARIOS.values() if s.is_active()]
