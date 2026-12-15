"""Inventory planning: forecast demand and suggest replenishment orders.

The whole calculation for ONE part at ONE location:

    forecast (units/month) = avg monthly sales of the last 3 full months x seasonality factor
    daily demand           = forecast / 30
    cover demand           = daily demand x (lead time + review period)
    safety stock           = daily demand x lead time x SAFETY_FACTOR
    net need               = cover demand + safety stock + child orders - on hand - on order
    suggested order        = 0 if net need <= 0, else net need rounded UP to the pack size

Multi-echelon (we plan bottom-up through the network):
    dealer    -> demand = its own sales history; orders from its regional warehouse
    regional  -> demand = sum of its dealers' forecasts + the dealers' orders right now
    central   -> demand = sum of the regional forecasts + the regional orders; orders from suppliers

Run by hand:   python -m syncora.inventory
"""
import math
from datetime import date, datetime

import pandas as pd

from syncora import config
from syncora.db import connect, query_df

PLAN_ORDER = ["DEALER", "REGIONAL", "CENTRAL"]   # children must be planned before parents


# ---------------------------------------------------------------- small pure functions (easy to test)

def forecast_months(business_date: date) -> list[pd.Period]:
    """The last 3 *full* calendar months before the business date, e.g. 2026-12-01 -> [Sep, Oct, Nov]."""
    current = pd.Period(business_date, freq="M")
    return [current - i for i in range(config.FORECAST_MONTHS, 0, -1)]


def seasonality_factor(business_date: date) -> float:
    """How much busier the coming month is than the months we averaged.

    Example for 2026-12-01: Dec index 1.00 / average(Sep 0.75, Oct 1.00, Nov 1.10) = 1.00 / 0.95 = 1.053
    """
    upcoming = config.SEASONALITY[business_date.month]
    history = [config.SEASONALITY[p.month] for p in forecast_months(business_date)]
    return upcoming / (sum(history) / len(history))


def round_up_to_pack(net_need: float, pack_size: int) -> int:
    """Never negative; otherwise round UP to a whole number of packs. 13 units, pack 12 -> 24."""
    if net_need <= 0:
        return 0
    return math.ceil(net_need / pack_size) * pack_size


def supersession_map(parts: pd.DataFrame) -> dict[str, str]:
    """Map every part to the part that is sold today, following replaced_by chains (A -> B -> C)."""
    replaced_by = dict(zip(parts.part_id, parts.replaced_by))
    final = {}
    for part in parts.part_id:
        current, seen = part, set()
        while pd.notna(replaced_by.get(current)) and current not in seen:   # 'seen' guards against loops
            seen.add(current)
            current = replaced_by[current]
        final[part] = current
    return final


# ---------------------------------------------------------------- forecasting

def dealer_average_sales(sales: pd.DataFrame, parts: pd.DataFrame, business_date: date) -> dict:
    """Average monthly units per (part, dealer) over the forecast window.

    Sales of superseded parts are counted under their replacement part, so a new part
    inherits the history of the part it replaces.
    """
    months = forecast_months(business_date)
    start = months[0].start_time.date().isoformat()
    end = months[-1].end_time.date().isoformat()
    window = sales[(sales.sale_date >= start) & (sales.sale_date <= end)].copy()

    window["part_id"] = window["part_id"].map(supersession_map(parts)).fillna(window["part_id"])
    totals = window.groupby(["part_id", "location_id"])["qty"].sum()
    return (totals / len(months)).to_dict()


# ---------------------------------------------------------------- planning

def plan(business_date: date = config.BUSINESS_DATE) -> pd.DataFrame:
    """Calculate a recommendation for every part at every location. Returns a DataFrame."""
    parts = query_df("SELECT * FROM parts")
    locations = query_df("SELECT * FROM locations")
    sales = query_df("SELECT sale_date, location_id, part_id, qty FROM sales")
    own_stock = query_df("SELECT * FROM stock")

    # Stock of a superseded part is still sellable, so it counts towards its replacement part.
    final_part = supersession_map(parts)
    own_stock["plan_part"] = own_stock.part_id.map(final_part).fillna(own_stock.part_id)
    plan_stock = own_stock.groupby(["plan_part", "location_id"])[["on_hand", "on_order"]].sum()
    own_stock = own_stock.set_index(["part_id", "location_id"])

    avg_sales = dealer_average_sales(sales, parts, business_date)
    factor = seasonality_factor(business_date)
    data_as_of = sales.sale_date.max() if len(sales) else None
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    results = {}   # (part_id, location_id) -> row dict, so parents can look up their children
    for part in parts.itertuples():
        for level in PLAN_ORDER:
            for loc in locations[locations.location_type == level].itertuples():
                row = {
                    "part_id": part.part_id, "location_id": loc.location_id, "location_type": level,
                    "order_from": part.supplier_id if level == "CENTRAL" else loc.parent_location,
                    "business_date": business_date.isoformat(), "data_as_of": data_as_of,
                    "pack_size": int(part.pack_size), "created_at": now, "note": None,
                }
                # Superseded parts show their own stock; active parts include stock of parts they replace.
                stock = own_stock if pd.notna(part.replaced_by) else plan_stock
                on_hand, on_order = 0, 0
                if (part.part_id, loc.location_id) in stock.index:
                    on_hand = int(stock.loc[(part.part_id, loc.location_id), "on_hand"])
                    on_order = int(stock.loc[(part.part_id, loc.location_id), "on_order"])
                row.update(on_hand=on_hand, on_order=on_order)

                # A superseded part is no longer bought - its demand moves to the replacement part.
                if pd.notna(part.replaced_by):
                    row.update(monthly_forecast=0.0, suggested_qty=0, child_orders=0,
                               note=f"Superseded by {part.replaced_by} - not ordered")
                    results[(part.part_id, loc.location_id)] = row
                    continue

                # 1) Monthly demand
                if level == "DEALER":
                    avg = avg_sales.get((part.part_id, loc.location_id), 0.0)
                    forecast = avg * factor
                    child_orders = 0
                    row.update(avg_monthly_sales=round(avg, 2), seasonality_factor=round(factor, 4))
                else:   # warehouse: demand flows up from its children
                    children = locations[locations.parent_location == loc.location_id].location_id
                    child_rows = [results[(part.part_id, c)] for c in children]
                    forecast = sum(r["monthly_forecast"] for r in child_rows)
                    child_orders = sum(r["suggested_qty"] for r in child_rows)

                # 2) Lead time: internal transfer for dealers/regionals, supplier lead time for central
                lead_time = int(part.lead_time_days) if level == "CENTRAL" else int(loc.transfer_lead_days)

                # 3) The formula
                daily = forecast / 30
                cover_demand = daily * (lead_time + config.REVIEW_PERIOD_DAYS)
                safety_stock = daily * lead_time * config.SAFETY_FACTOR
                net_need = cover_demand + safety_stock + child_orders - on_hand - on_order
                suggested = round_up_to_pack(net_need, int(part.pack_size))

                row.update(monthly_forecast=forecast, lead_time_days=lead_time,
                           cover_demand=round(cover_demand, 2), safety_stock=round(safety_stock, 2),
                           child_orders=child_orders, net_need=round(net_need, 2), suggested_qty=suggested)
                results[(part.part_id, loc.location_id)] = row

    df = pd.DataFrame(results.values())
    df["monthly_forecast"] = df["monthly_forecast"].round(2)
    return df


def save_recommendations(df: pd.DataFrame, run_id: int | None = None) -> None:
    """Replace the previous plan with this one (we only keep the latest plan)."""
    df = df.assign(run_id=run_id)
    with connect() as conn:
        conn.execute("DELETE FROM recommendations")
        df.to_sql("recommendations", conn, if_exists="append", index=False)


def run_planning(business_date: date = config.BUSINESS_DATE, run_id: int | None = None) -> pd.DataFrame:
    """Plan and save. This is what the nightly job calls."""
    df = plan(business_date)
    save_recommendations(df, run_id)
    return df


# ---------------------------------------------------------------- command line demo

if __name__ == "__main__":
    pd.set_option("display.width", 200)
    result = run_planning()
    print(f"Business date {config.BUSINESS_DATE} | forecast window "
          f"{', '.join(str(m) for m in forecast_months(config.BUSINESS_DATE))} | "
          f"seasonality factor {seasonality_factor(config.BUSINESS_DATE):.3f} | "
          f"data as of {result.data_as_of.iloc[0]}\n")

    cols = ["location_id", "order_from", "monthly_forecast", "lead_time_days", "cover_demand",
            "safety_stock", "child_orders", "on_hand", "on_order", "net_need", "pack_size", "suggested_qty"]
    print("Multi-echelon chain for FLT-OIL-001 (engine oil filter):")
    print(result[result.part_id == "FLT-OIL-001"][cols].to_string(index=False))

    print("\nSuggested orders to suppliers (central warehouse CWH-PUNE):")
    print(result[result.location_type == "CENTRAL"][["part_id", "order_from", "monthly_forecast",
          "lead_time_days", "on_hand", "on_order", "pack_size", "suggested_qty"]].to_string(index=False))
    print(f"\nSaved {len(result)} rows to the recommendations table.")
