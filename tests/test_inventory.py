"""Key tests for the inventory planning formula and the multi-echelon roll-up."""
from datetime import date

import pytest

from syncora import inventory
from syncora.db import query_df


# ---------------------------------------------------------------- pure formula tests

@pytest.mark.parametrize("net_need, pack, expected", [
    (13, 12, 24),     # 13 units needed, packs of 12 -> must buy 2 packs
    (12, 12, 12),     # exact multiple stays the same
    (0.1, 12, 12),    # even a fraction of a unit triggers one full pack
    (0, 12, 0),       # nothing needed -> no order
    (-35, 12, 0),     # overstocked -> never a negative order
])
def test_round_up_to_pack(net_need, pack, expected):
    assert inventory.round_up_to_pack(net_need, pack) == expected


def test_seasonality_factor_for_december():
    # Dec index 1.00 / average(Sep 0.75, Oct 1.00, Nov 1.10) = 1 / 0.95
    assert inventory.seasonality_factor(date(2026, 12, 1)) == pytest.approx(1 / 0.95)


def test_supersession_map_follows_chains():
    import pandas as pd
    parts = pd.DataFrame({"part_id": ["A", "B", "C"], "replaced_by": ["B", "C", None]})
    assert inventory.supersession_map(parts) == {"A": "C", "B": "C", "C": "C"}


# ---------------------------------------------------------------- whole-plan test on seed data

def test_multi_echelon_rollup(fresh_db):
    plan = inventory.run_planning(date(2026, 12, 1))
    locations = query_df("SELECT location_id, parent_location FROM locations")

    for part_id, rows in plan.groupby("part_id"):
        by_loc = rows.set_index("location_id")
        for parent in ["RWH-NORTH", "RWH-SOUTH", "CWH-PUNE"]:
            children = locations[locations.parent_location == parent].location_id
            # A warehouse's demand = its children's forecasts, and its child_orders = their orders
            assert by_loc.loc[parent, "monthly_forecast"] == pytest.approx(
                by_loc.loc[children, "monthly_forecast"].sum(), abs=0.05)
            assert by_loc.loc[parent, "child_orders"] == by_loc.loc[children, "suggested_qty"].sum()

    # Every suggestion is a whole number of packs and never negative
    assert (plan.suggested_qty >= 0).all()
    assert (plan.suggested_qty % plan.pack_size == 0).all()
    # The plan was saved
    assert len(query_df("SELECT * FROM recommendations")) == len(plan)
