"""Key tests for the dealer (retail) view."""
import pytest

from syncora import inventory, retail


@pytest.mark.parametrize("on_hand, monthly_forecast, lead_time, expected", [
    (0, 30, 2, "HIGH"),        # 0 days of cover < 2-day lead time
    (5, 30, 2, "MEDIUM"),      # 5 days < 2 + 7 review days
    (10, 30, 2, "LOW"),        # 10 days >= 9
    (8, 0, 3, "NO DEMAND"),    # nothing forecast -> risk not applicable
])
def test_risk_level(on_hand, monthly_forecast, lead_time, expected):
    assert retail.risk_level(on_hand, monthly_forecast, lead_time) == expected


def test_dead_stock_and_nearby_lookup(fresh_db):
    inventory.run_planning()

    dead = retail.dead_stock()
    dead_pairs = set(zip(dead.dealer_id, dead.part_id))
    assert ("DLR-JAIPUR", "TYR-RR-001") in dead_pairs    # no tyre sale since June
    assert ("DLR-BLR", "PMP-HYD-001") in dead_pairs      # no pump sale since April

    # Delhi has no tyres; Jaipur (about 240 km away) has 8 it does not need.
    nearby = retail.find_nearby_stock("TYR-RR-001", "DLR-DELHI")
    first = nearby.iloc[0]
    assert first.dealer_id == "DLR-JAIPUR"
    assert first.spare_qty == 8
    assert 220 < first.distance_km < 260
