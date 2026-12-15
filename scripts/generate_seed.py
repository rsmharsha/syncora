"""Generate Syncora's simulated transactional seed data.

Master data (parts, suppliers, locations, price rules...) is maintained by hand
in data/seed/*.csv. This script simulates the *transactional* data:

    data/seed/sales.csv              12 months of daily dealer sales (up to 2026-11-29)
    data/seed/stock.csv              stock snapshot per part per location
    data/seed/exchange_rates.csv     monthly GBP/EUR -> INR rates
    data/seed/inbound/*.csv          the files "SAP drops tonight" (sales + FX for 2026-11-30)

It uses a fixed random seed, so running it again produces identical files.
You only need to run it if you change the demand model:
    python scripts/generate_seed.py
"""
import math
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import syncora" when run as a script
from syncora import config  # noqa: E402

rng = np.random.default_rng(42)

HISTORY_START = date(2025, 12, 1)
HISTORY_END = date(2026, 11, 29)   # last day in the seed history
TONIGHT = date(2026, 11, 30)       # this day's sales arrive as an inbound file

# Average units sold per day by a "size 1.0" dealer in a normal month.
BASE_DAILY_DEMAND = {
    "FLT-OIL-001": 3.0,    # oil filters move fast
    "HSE-HYD-001": 0.8,
    "TYR-RR-001": 0.15,    # tyres are expensive and slow
    "BKT-TTH-001": 1.5,
    "BLT-FAN-001": 0.6,
    "BRK-PAD-001": 0.4,
    "PMP-HYD-001": 0.06,   # pumps are rare, very expensive repairs
    "SEL-KIT-001": 0.7,
}

# Bigger dealers sell more.
DEALER_SIZE = {"DLR-DELHI": 1.3, "DLR-JAIPUR": 0.8, "DLR-CHENNAI": 1.2, "DLR-BLR": 1.0}

SUNDAY_FACTOR = 0.3   # most dealers are closed or half-day on Sunday


def expected_daily_demand(day: date, dealer: str, part: str) -> float:
    """Average demand for one dealer/part/day: base x dealer size x season x weekday."""
    rate = BASE_DAILY_DEMAND[part] * DEALER_SIZE[dealer] * config.SEASONALITY[day.month]
    if day.weekday() == 6:
        rate *= SUNDAY_FACTOR

    # Story events that create realistic dead stock for the Retail view:
    if dealer == "DLR-JAIPUR" and part == "TYR-RR-001" and day >= date(2026, 7, 1):
        rate = 0.0   # Jaipur's big quarry customer switched to tracked machines -> no more tyre sales
    if dealer == "DLR-BLR" and part == "PMP-HYD-001" and day >= date(2026, 6, 1):
        rate = 0.0   # Bengaluru stopped selling pumps (customers go to an authorised repair shop)
    return rate


def sales_for_day(day: date) -> list[dict]:
    """Simulate one day of sales for every dealer and part (Poisson-distributed quantities)."""
    rows = []
    for dealer in config.DEALERS:
        for part in BASE_DAILY_DEMAND:
            qty = int(rng.poisson(expected_daily_demand(day, dealer, part)))
            if qty > 0:
                rows.append({"sale_date": day.isoformat(), "location_id": dealer, "part_id": part, "qty": qty})
    return rows


def monthly_demand(dealer: str, part: str) -> float:
    """Rough expected monthly demand in December (used only to size the stock snapshot)."""
    weekday_avg = (6 + SUNDAY_FACTOR) / 7
    return BASE_DAILY_DEMAND[part] * DEALER_SIZE[dealer] * 30 * weekday_avg * config.SEASONALITY[12]


def build_stock(parts: pd.DataFrame) -> pd.DataFrame:
    """Create a stock snapshot: dealers hold ~0.05-0.45 months, regionals ~0.2-0.8, central ~0.8-2.0."""
    pack = dict(zip(parts.part_id, parts.pack_size))
    regions = {"RWH-NORTH": ["DLR-DELHI", "DLR-JAIPUR"], "RWH-SOUTH": ["DLR-CHENNAI", "DLR-BLR"]}
    rows = []

    def round_to_pack(qty: float, part: str) -> int:
        return int(math.ceil(qty / pack[part]) * pack[part]) if qty > 0 else 0

    for part in BASE_DAILY_DEMAND:
        for dealer in config.DEALERS:
            m = monthly_demand(dealer, part)
            on_order = pack[part] if rng.random() < 0.3 else 0
            rows.append({"part_id": part, "location_id": dealer,
                         "on_hand": int(round(m * rng.uniform(0.05, 0.45))), "on_order": on_order})
        for rwh, dealers in regions.items():
            m = sum(monthly_demand(d, part) for d in dealers)
            on_order = round_to_pack(m * 0.5, part) if rng.random() < 0.3 else 0
            rows.append({"part_id": part, "location_id": rwh,
                         "on_hand": int(round(m * rng.uniform(0.2, 0.8))), "on_order": on_order})
        m = sum(monthly_demand(d, part) for d in config.DEALERS)
        on_order = round_to_pack(m, part) if rng.random() < 0.4 else 0
        rows.append({"part_id": part, "location_id": "CWH-PUNE",
                     "on_hand": int(round(m * rng.uniform(0.8, 2.0))), "on_order": on_order})

    stock = pd.DataFrame(rows)

    # Hand-picked situations so the Retail view has something interesting to show:
    def set_stock(part, loc, on_hand, on_order=0):
        mask = (stock.part_id == part) & (stock.location_id == loc)
        stock.loc[mask, ["on_hand", "on_order"]] = [on_hand, on_order]

    set_stock("TYR-RR-001", "DLR-DELHI", 0)    # Delhi is out of tyres -> stock-out risk
    set_stock("TYR-RR-001", "DLR-JAIPUR", 8)   # Jaipur has 8 tyres nobody buys -> dead stock / transfer candidate
    set_stock("PMP-HYD-001", "DLR-BLR", 3)     # 3 expensive pumps not sold since June -> dead stock
    return stock


def build_exchange_rates() -> pd.DataFrame:
    """Monthly rates on the 1st of each month, drifting slowly upwards with small noise."""
    rows = []
    for i in range(12):
        month_start = date(2025 + (11 + i) // 12, (11 + i) % 12 + 1, 1)
        rows.append({"rate_date": month_start.isoformat(), "currency": "GBP",
                     "inr_per_unit": round(117.0 + i * 0.25 + rng.normal(0, 0.4), 2)})
        rows.append({"rate_date": month_start.isoformat(), "currency": "EUR",
                     "inr_per_unit": round(101.5 + i * 0.22 + rng.normal(0, 0.3), 2)})
    return pd.DataFrame(rows)


def main() -> None:
    parts = pd.read_csv(config.SEED_DIR / "parts.csv")

    # 1) Sales history
    history = []
    day = HISTORY_START
    while day <= HISTORY_END:
        history.extend(sales_for_day(day))
        day += timedelta(days=1)
    pd.DataFrame(history).to_csv(config.SEED_DIR / "sales.csv", index=False)

    # 2) Tonight's inbound sales file, including a bulk fleet order in Delhi
    tonight = sales_for_day(TONIGHT)
    tonight.append({"sale_date": TONIGHT.isoformat(), "location_id": "DLR-DELHI",
                    "part_id": "FLT-OIL-001", "qty": 60})   # fleet customer bought 60 oil filters
    config.SEED_INBOUND_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(tonight).to_csv(config.SEED_INBOUND_DIR / f"sales_{TONIGHT}.csv", index=False)

    # 3) Exchange rates history + tonight's FX file
    build_exchange_rates().to_csv(config.SEED_DIR / "exchange_rates.csv", index=False)
    pd.DataFrame([
        {"rate_date": TONIGHT.isoformat(), "currency": "GBP", "inr_per_unit": 119.85},
        {"rate_date": TONIGHT.isoformat(), "currency": "EUR", "inr_per_unit": 104.35},
    ]).to_csv(config.SEED_INBOUND_DIR / f"fx_rates_{TONIGHT}.csv", index=False)

    # 4) Stock snapshot
    build_stock(parts).to_csv(config.SEED_DIR / "stock.csv", index=False)

    print(f"sales history rows : {len(history):,}  ({HISTORY_START} -> {HISTORY_END})")
    print(f"tonight's sales    : {len(tonight)} rows -> data/seed/inbound/sales_{TONIGHT}.csv")
    print("stock, exchange_rates and fx inbound file written.")


if __name__ == "__main__":
    main()
