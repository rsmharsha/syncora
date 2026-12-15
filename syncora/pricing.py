"""Pricing: dealer and retail prices for every part, plus the export to the customer's ERP.

For ONE part:
    cost in INR   = supplier unit cost x exchange rate (INR per GBP/EUR; 1 for INR parts)
    dealer price  = cost in INR x (1 + dealer margin % for the part class)
    list price    = dealer price x (1 + retail markup % for the part class)
    retail price  = list price, except for common parts (price rule cap_to_competitor = 1):
                    capped at cheapest competitor x (1 + tolerance %), but never below the dealer price

Run by hand:  python -m syncora.pricing
"""
import os
from datetime import date, datetime

import pandas as pd

from syncora import config
from syncora.db import connect, query_df
from syncora.fx import latest_rates


# ---------------------------------------------------------------- the formula (pure, easy to test)

def price_one(cost_inr: float, margin_pct: float, markup_pct: float,
              competitor_price: float | None = None, cap_to_competitor: bool = False,
              tolerance_pct: float = 0.0) -> dict:
    """Price a single part. Returns dealer, list and retail price plus whether the cap kicked in."""
    dealer = cost_inr * (1 + margin_pct / 100)
    list_price = dealer * (1 + markup_pct / 100)
    retail = list_price
    if cap_to_competitor and competitor_price is not None and not pd.isna(competitor_price):
        cap = competitor_price * (1 + tolerance_pct / 100)
        retail = max(dealer, min(list_price, cap))   # stay near the market, but never sell below dealer price
    return {
        "dealer_price": round(dealer, 2),
        "list_price": round(list_price, 2),
        "retail_price": round(retail, 2),
        "capped": int(round(retail, 2) < round(list_price, 2)),
    }


# ---------------------------------------------------------------- inputs

def cheapest_competitor(business_date: date = config.BUSINESS_DATE) -> dict[str, float]:
    """Cheapest competitor price per part, using each competitor's latest observation."""
    df = query_df(
        """
        SELECT part_id, MIN(price_inr) AS competitor_price
        FROM competitor_prices c
        WHERE observed_date = (SELECT MAX(observed_date) FROM competitor_prices x
                               WHERE x.part_id = c.part_id AND x.competitor = c.competitor
                                 AND x.observed_date <= ?)
        GROUP BY part_id
        """,
        (business_date.isoformat(),),
    )
    return dict(zip(df.part_id, df.competitor_price))


# ---------------------------------------------------------------- price list

def calculate_prices(business_date: date = config.BUSINESS_DATE) -> pd.DataFrame:
    """Price every part. Parts whose currency has no exchange rate get status ERROR / PRC-001."""
    parts = query_df(
        """
        SELECT p.part_id, p.description, p.part_class, p.unit_cost, p.currency,
               r.dealer_margin_pct, r.retail_markup_pct, r.cap_to_competitor, r.competitor_tolerance_pct
        FROM parts p
        JOIN price_rules r ON r.part_class = p.part_class
        ORDER BY p.part_id
        """
    )
    rates = latest_rates(business_date)
    competitor = cheapest_competitor(business_date)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    rows = []
    for p in parts.itertuples():
        row = {
            "part_id": p.part_id, "description": p.description, "part_class": p.part_class,
            "unit_cost": p.unit_cost, "currency": p.currency,
            "dealer_margin_pct": p.dealer_margin_pct, "retail_markup_pct": p.retail_markup_pct,
            "competitor_price": competitor.get(p.part_id),
            "status": "OK", "error_code": None,
            "business_date": business_date.isoformat(), "calculated_at": now,
        }
        rate = rates.get(p.currency)
        if rate is None:   # never guess a rate - a wrong price is worse than no new price
            row.update(status="ERROR", error_code="PRC-001")
        else:
            cost_inr = p.unit_cost * rate
            row.update(fx_rate=rate, cost_inr=round(cost_inr, 2), **price_one(
                cost_inr, p.dealer_margin_pct, p.retail_markup_pct,
                competitor.get(p.part_id), bool(p.cap_to_competitor), p.competitor_tolerance_pct))
        rows.append(row)
    return pd.DataFrame(rows)


def save_prices(df: pd.DataFrame, run_id: int | None = None) -> None:
    """Replace the previous price list with this one."""
    with connect() as conn:
        conn.execute("DELETE FROM price_list")
        df.assign(run_id=run_id).to_sql("price_list", conn, if_exists="append", index=False)


def run_pricing(business_date: date = config.BUSINESS_DATE, run_id: int | None = None) -> pd.DataFrame:
    """Calculate and save. This is what the nightly job calls."""
    df = calculate_prices(business_date)
    save_prices(df, run_id)
    return df


# ---------------------------------------------------------------- ERP export

def export_path():
    return config.OUTBOUND_DIR / config.ERP_EXPORT_FILE


def export_erp_prices(business_date: date = config.BUSINESS_DATE) -> int:
    """Write the price list to erp_price_export.csv for the customer's ERP. Returns rows written.

    We write to a temporary file first and then swap it in, so if anything fails
    the ERP keeps reading the previous (complete) file - it never sees half a file.
    """
    prices = query_df(
        "SELECT part_id, description, dealer_price, retail_price FROM price_list "
        "WHERE status = 'OK' ORDER BY part_id"
    )
    out = prices.rename(columns={"dealer_price": "dealer_price_inr", "retail_price": "retail_price_inr"})
    out["valid_from"] = business_date.isoformat()
    out["exported_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    config.OUTBOUND_DIR.mkdir(parents=True, exist_ok=True)
    final = export_path()
    tmp = final.with_suffix(".tmp")
    try:
        out.to_csv(tmp, index=False, encoding=config.ERP_EXPORT_ENCODING)
        os.replace(tmp, final)   # atomic swap
    finally:
        if tmp.exists():
            tmp.unlink()
    return len(out)


def erp_export_status() -> tuple[dict, pd.DataFrame]:
    """Compare Syncora's current price list with what the ERP last received.

    Returns (summary dict, per-part comparison). A part is 'in sync' when both the
    dealer and retail price in the ERP file match the current price list.
    """
    prices = query_df("SELECT part_id, description, dealer_price AS syncora_dealer, "
                      "retail_price AS syncora_retail, status FROM price_list ORDER BY part_id")
    path = export_path()
    if path.exists():
        erp = pd.read_csv(path).rename(columns={"dealer_price_inr": "erp_dealer", "retail_price_inr": "erp_retail"})
        exported_at = erp.exported_at.max() if len(erp) else None
    else:
        erp = pd.DataFrame(columns=["part_id", "erp_dealer", "erp_retail"])
        exported_at = None

    merged = prices.merge(erp[["part_id", "erp_dealer", "erp_retail"]], on="part_id", how="left")
    merged["in_sync"] = ((merged.syncora_dealer - merged.erp_dealer).abs() < 0.01) & \
                        ((merged.syncora_retail - merged.erp_retail).abs() < 0.01)
    summary = {
        "file_exists": path.exists(),
        "exported_at": exported_at,
        "parts_in_erp": int(merged.erp_retail.notna().sum()),
        "parts_out_of_sync": int((~merged.in_sync).sum()),
    }
    return summary, merged


# ---------------------------------------------------------------- command line demo

if __name__ == "__main__":
    pd.set_option("display.width", 220)
    prices = run_pricing()
    rates = latest_rates()
    print(f"Business date {config.BUSINESS_DATE} | rates used: GBP {rates.get('GBP')}, EUR {rates.get('EUR')}\n")
    print(prices[["part_id", "part_class", "unit_cost", "currency", "fx_rate", "cost_inr", "dealer_price",
                  "list_price", "competitor_price", "retail_price", "capped", "status"]].to_string(index=False))

    rows = export_erp_prices()
    print(f"\nExported {rows} prices to {export_path().relative_to(config.ROOT)}")
    summary, _ = erp_export_status()
    print("ERP export status:", summary)
