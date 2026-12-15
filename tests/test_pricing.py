"""Key tests for pricing and the ERP export."""
import pytest

from syncora import pricing
from syncora.db import connect


def test_price_one_repair_part_is_never_capped():
    p = pricing.price_one(cost_inr=1000, margin_pct=40, markup_pct=40)
    assert p == {"dealer_price": 1400.0, "list_price": 1960.0, "retail_price": 1960.0, "capped": 0}


def test_price_one_caps_common_part_near_competitor():
    # 380 -> dealer 475 -> list 617.50; cheapest competitor 579 + 5% = 607.95 -> capped
    p = pricing.price_one(380, 25, 30, competitor_price=579, cap_to_competitor=True, tolerance_pct=5)
    assert p["retail_price"] == pytest.approx(607.95)
    assert p["capped"] == 1


def test_price_one_never_below_dealer_price():
    # Competitor at 400 (+5% = 420) is below our dealer price 475 -> floor at 475
    p = pricing.price_one(380, 25, 30, competitor_price=400, cap_to_competitor=True, tolerance_pct=5)
    assert p["retail_price"] == p["dealer_price"] == 475.0


def test_missing_exchange_rate_marks_part_as_error(fresh_db):
    with connect() as conn:
        conn.execute("DELETE FROM exchange_rates WHERE currency = 'EUR'")
    prices = pricing.calculate_prices().set_index("part_id")
    assert prices.loc["BKT-TTH-001", "status"] == "ERROR"        # EUR part
    assert prices.loc["BKT-TTH-001", "error_code"] == "PRC-001"
    assert prices.loc["FLT-OIL-001", "status"] == "OK"           # INR part unaffected


def test_failed_export_keeps_previous_erp_file(fresh_db):
    pricing.run_pricing()
    pricing.export_erp_prices()
    old_file = pricing.export_path().read_text()

    # A cost increase plus a description with a non-ASCII character the export cannot encode
    with connect() as conn:
        conn.execute("UPDATE parts SET unit_cost = 21, description = 'Seal kit Ø50' WHERE part_id = 'SEL-KIT-001'")
    pricing.run_pricing()
    with pytest.raises(UnicodeEncodeError):
        pricing.export_erp_prices()

    assert pricing.export_path().read_text() == old_file           # ERP still has the complete old file
    summary, compare = pricing.erp_export_status()
    assert summary["parts_out_of_sync"] == 1
    assert not compare.set_index("part_id").loc["SEL-KIT-001", "in_sync"]
