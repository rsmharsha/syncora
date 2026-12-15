"""Retail (dealer) view.

Answers the four questions a dealer asks every morning:
  1. What should I reorder?                 -> dealer_view()  (suggested_qty from the latest plan)
  2. What is about to run out?              -> dealer_view()  (days_of_cover + stockout_risk)
  3. What is sitting on my shelf unsold?    -> dead_stock()
  4. Who nearby could lend me a part today? -> find_nearby_stock()

Reads the latest plan from the `recommendations` table, so planning must have run first.
Run by hand:  python -m syncora.retail
"""
import math
from datetime import date, timedelta

import pandas as pd

from syncora import config
from syncora.db import query_df
from syncora.fx import cost_in_inr


# ---------------------------------------------------------------- small pure functions

def risk_level(on_hand: float, monthly_forecast: float, lead_time_days: float) -> str:
    """Stock-out risk from days of cover (= on hand / daily forecast).

    HIGH   : runs out before a replenishment could even arrive (cover < lead time)
    MEDIUM : runs out before the next weekly order cycle completes (cover < lead time + review period)
    LOW    : enough stock
    """
    if not monthly_forecast or monthly_forecast <= 0:
        return "NO DEMAND"
    days_of_cover = on_hand / (monthly_forecast / 30)
    if days_of_cover < lead_time_days:
        return "HIGH"
    if days_of_cover < lead_time_days + config.REVIEW_PERIOD_DAYS:
        return "MEDIUM"
    return "LOW"


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance between two points on Earth (haversine formula)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_lat, d_lon = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(d_lon / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))   # 6371 km = Earth's radius


# ---------------------------------------------------------------- dealer views

def dealer_view(dealer_id: str | None = None) -> pd.DataFrame:
    """One row per dealer per part: stock, forecast, suggested order, days of cover and risk."""
    df = query_df(
        """
        SELECT r.location_id AS dealer_id, l.name AS dealer_name, r.part_id, p.description,
               r.on_hand, r.on_order, r.monthly_forecast, r.lead_time_days,
               r.cover_demand, r.safety_stock, r.suggested_qty, r.order_from, r.note
        FROM recommendations r
        JOIN parts p      ON p.part_id = r.part_id
        JOIN locations l  ON l.location_id = r.location_id
        WHERE r.location_type = 'DEALER'
        ORDER BY r.location_id, r.part_id
        """
    )
    if dealer_id:
        df = df[df.dealer_id == dealer_id]

    daily = df.monthly_forecast / 30
    df["days_of_cover"] = (df.on_hand / daily).where(daily > 0).round(1)
    df["stockout_risk"] = [risk_level(r.on_hand, r.monthly_forecast, r.lead_time_days)
                           for r in df.itertuples()]
    return df.reset_index(drop=True)


def dead_stock(dealer_id: str | None = None, business_date: date = config.BUSINESS_DATE,
               days: int = config.DEAD_STOCK_DAYS) -> pd.DataFrame:
    """Dealer stock with no sale in the last `days` days (or never sold), valued at cost in INR."""
    df = query_df(
        """
        SELECT s.location_id AS dealer_id, s.part_id, p.description, s.on_hand,
               (SELECT MAX(sale_date) FROM sales x
                WHERE x.part_id = s.part_id AND x.location_id = s.location_id
                  AND x.sale_date < :bd) AS last_sale_date
        FROM stock s
        JOIN parts p     ON p.part_id = s.part_id
        JOIN locations l ON l.location_id = s.location_id
        WHERE l.location_type = 'DEALER' AND s.on_hand > 0
        """,
        {"bd": business_date.isoformat()},
    )
    if dealer_id:
        df = df[df.dealer_id == dealer_id]

    cutoff = (business_date - timedelta(days=days)).isoformat()
    df = df[df.last_sale_date.isna() | (df.last_sale_date < cutoff)].copy()

    last_sale = pd.to_datetime(df.last_sale_date)
    df["days_since_sale"] = (pd.Timestamp(business_date) - last_sale).dt.days
    df["stock_value_inr"] = (df.on_hand * df.part_id.map(cost_in_inr(business_date))).round(0)
    return df.sort_values("stock_value_inr", ascending=False).reset_index(drop=True)


def find_nearby_stock(part_id: str, dealer_id: str) -> pd.DataFrame:
    """Other dealers holding MORE of this part than they need themselves, nearest first.

    keep  = what that dealer needs for its own customers (cover demand + safety stock, rounded up)
    spare = on hand - keep, never below 0
    """
    view = dealer_view()
    others = view[(view.part_id == part_id) & (view.dealer_id != dealer_id)].copy()
    keep = (others.cover_demand.fillna(0) + others.safety_stock.fillna(0)).apply(math.ceil)
    others["keep_qty"] = keep
    others["spare_qty"] = (others.on_hand - keep).clip(lower=0)

    locs = query_df("SELECT location_id, city, latitude, longitude FROM locations").set_index("location_id")
    me = locs.loc[dealer_id]
    others["city"] = others.dealer_id.map(locs.city)
    others["distance_km"] = [
        round(distance_km(me.latitude, me.longitude, locs.loc[d, "latitude"], locs.loc[d, "longitude"]))
        for d in others.dealer_id
    ]
    cols = ["dealer_id", "dealer_name", "city", "distance_km", "on_hand", "keep_qty", "spare_qty"]
    return others[others.spare_qty > 0].sort_values("distance_km")[cols].reset_index(drop=True)


def dealer_summary(business_date: date = config.BUSINESS_DATE) -> pd.DataFrame:
    """One KPI row per dealer: lines/units to order, high-risk lines, dead stock count and value."""
    view = dealer_view()
    dead = dead_stock(business_date=business_date)
    summary = view.groupby(["dealer_id", "dealer_name"]).agg(
        lines_to_order=("suggested_qty", lambda s: int((s > 0).sum())),
        units_to_order=("suggested_qty", "sum"),
        high_risk_lines=("stockout_risk", lambda s: int((s == "HIGH").sum())),
    ).reset_index()
    dead_kpis = dead.groupby("dealer_id").agg(dead_stock_lines=("part_id", "count"),
                                              dead_stock_value_inr=("stock_value_inr", "sum"))
    summary = summary.merge(dead_kpis, on="dealer_id", how="left").fillna(
        {"dead_stock_lines": 0, "dead_stock_value_inr": 0})
    return summary.astype({"dead_stock_lines": int, "dead_stock_value_inr": int})


# ---------------------------------------------------------------- command line demo

if __name__ == "__main__":
    pd.set_option("display.width", 200)
    if query_df("SELECT COUNT(*) AS n FROM recommendations").n[0] == 0:
        from syncora.inventory import run_planning
        run_planning()

    print("Dealer summary:")
    print(dealer_summary().to_string(index=False))

    print("\nDLR-DELHI - reorder suggestions and stock-out risk:")
    cols = ["part_id", "description", "on_hand", "on_order", "monthly_forecast",
            "days_of_cover", "stockout_risk", "suggested_qty"]
    print(dealer_view("DLR-DELHI")[cols].to_string(index=False))

    print("\nDead stock (no sale in 90+ days) across all dealers:")
    print(dead_stock()[["dealer_id", "part_id", "description", "on_hand", "last_sale_date",
                        "days_since_sale", "stock_value_inr"]].to_string(index=False))

    print("\nDLR-DELHI is out of tyres - who nearby can lend some?")
    print(find_nearby_stock("TYR-RR-001", "DLR-DELHI").to_string(index=False))
