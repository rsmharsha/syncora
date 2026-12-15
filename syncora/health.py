"""Data health checks.

Each check is defined ONCE here and used by:
  - the nightly jobs           -> to log warnings with error codes
  - the scenario script        -> to show which failure scenarios are currently active
  - the AI fix verifier        -> to prove a fix actually removed the symptom
  - the dashboard              -> to show a red/green health panel
"""
from datetime import date, timedelta

import pandas as pd

from syncora import config
from syncora.db import query_df
from syncora.pricing import erp_export_status


def duplicate_sales() -> pd.DataFrame:
    """(date, dealer, part) combinations that were loaded more than once."""
    return query_df(
        """
        SELECT sale_date, location_id, part_id, COUNT(*) AS copies,
               GROUP_CONCAT(source_file, ' | ') AS source_files
        FROM sales
        GROUP BY sale_date, location_id, part_id
        HAVING COUNT(*) > 1
        ORDER BY sale_date
        """
    )


def sales_freshness(business_date: date = config.BUSINESS_DATE) -> dict:
    """Is there sales data up to yesterday? Lists the daily files that should have arrived."""
    expected = business_date - timedelta(days=1)
    latest = query_df("SELECT MAX(sale_date) AS d FROM sales").d[0]
    latest_date = date.fromisoformat(latest) if latest else None
    # Every day after the latest sales date, up to yesterday, is a daily file that never arrived.
    first_missing = latest_date + timedelta(days=1) if latest_date else expected
    missing = []
    day = first_missing
    while day <= expected:
        missing.append(f"sales_{day.isoformat()}.csv")
        day += timedelta(days=1)
    return {"latest": latest, "expected": expected.isoformat(), "stale": bool(missing), "missing_files": missing}


def oversized_orders() -> pd.DataFrame:
    """Dealer suggestions far bigger than the demand they should cover (classic wrong pack size)."""
    return query_df(
        """
        SELECT part_id, location_id, suggested_qty, monthly_forecast, pack_size
        FROM recommendations
        WHERE location_type = 'DEALER'
          AND suggested_qty > ? * MAX(monthly_forecast, 1)
        ORDER BY suggested_qty DESC
        """,
        (config.BIG_ORDER_FACTOR,),
    )


def zero_forecast_parts() -> list[str]:
    """Active (not superseded) parts with zero forecast at every dealer."""
    df = query_df(
        """
        SELECT part_id FROM recommendations
        WHERE location_type = 'DEALER' AND note IS NULL
        GROUP BY part_id
        HAVING SUM(monthly_forecast) = 0
        """
    )
    return list(df.part_id)


def fx_jumps(business_date: date = config.BUSINESS_DATE) -> pd.DataFrame:
    """Currencies whose latest rate moved more than FX_JUMP_LIMIT from the rate before it."""
    rows = []
    for currency in ["EUR", "GBP"]:
        rates = query_df(
            "SELECT rate_date, inr_per_unit, source_file FROM exchange_rates "
            "WHERE currency = ? AND rate_date <= ? ORDER BY rate_date DESC LIMIT 2",
            (currency, business_date.isoformat()),
        )
        if len(rates) < 2:
            continue
        new, old = rates.iloc[0], rates.iloc[1]
        change = (new.inr_per_unit - old.inr_per_unit) / old.inr_per_unit
        if abs(change) > config.FX_JUMP_LIMIT:
            rows.append({"currency": currency, "old_rate": old.inr_per_unit, "old_date": old.rate_date,
                         "new_rate": new.inr_per_unit, "new_date": new.rate_date,
                         "change_pct": round(change * 100, 1), "source_file": new.source_file})
    return pd.DataFrame(rows)


def erp_out_of_sync() -> int:
    """How many parts have a different price in the ERP file than in Syncora's price list."""
    summary, _ = erp_export_status()
    return summary["parts_out_of_sync"]


def run_all(business_date: date = config.BUSINESS_DATE) -> pd.DataFrame:
    """All checks as one table for the dashboard: check, ok (True/False), detail."""
    fresh = sales_freshness(business_date)
    dupes, big, zero, fx, erp = (duplicate_sales(), oversized_orders(), zero_forecast_parts(),
                                 fx_jumps(business_date), erp_out_of_sync())
    return pd.DataFrame([
        {"check": "No duplicate sales rows", "ok": dupes.empty,
         "detail": f"{len(dupes)} duplicated (date, dealer, part) rows" if len(dupes) else "OK"},
        {"check": "Sales data up to date", "ok": not fresh["stale"],
         "detail": f"latest {fresh['latest']}, expected {fresh['expected']}" if fresh["stale"] else f"up to {fresh['latest']}"},
        {"check": "Order sizes plausible", "ok": big.empty,
         "detail": f"{len(big)} dealer order(s) > {config.BIG_ORDER_FACTOR}x forecast" if len(big) else "OK"},
        {"check": "Every active part has demand", "ok": not zero,
         "detail": f"zero forecast: {', '.join(zero)}" if zero else "OK"},
        {"check": "Exchange rates plausible", "ok": fx.empty,
         "detail": "; ".join(f"{r.currency} {r.old_rate} -> {r.new_rate}" for r in fx.itertuples()) if len(fx) else "OK"},
        {"check": "ERP prices in sync", "ok": erp == 0,
         "detail": f"{erp} part(s) out of sync" if erp else "OK"},
    ])
