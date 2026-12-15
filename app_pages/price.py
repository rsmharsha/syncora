"""Price: supplier cost -> INR -> dealer and retail price, and what the customer's ERP actually has."""
import streamlit as st

from app_pages.common import badge, line_chart, show_flash
from syncora import config
from syncora.db import query_df
from syncora.pricing import erp_export_status

st.title("Pricing")
st.caption("Dealer price = cost in INR x (1 + margin of the part class). Retail = dealer price x (1 + markup), "
           "capped near the cheapest competitor for Consumable and Wear parts (never below the dealer price).")
show_flash()

# ---------------------------------------------------------------- ERP sync status
summary, compare = erp_export_status()
c1, c2, c3 = st.columns(3)
c1.metric("ERP file last exported", summary["exported_at"][5:16] if summary["exported_at"] else "never",
          help=f"Full timestamp: {summary['exported_at']}", border=True)
c2.metric("Parts in the ERP file", summary["parts_in_erp"], border=True)
c3.metric("Parts out of sync", summary["parts_out_of_sync"], border=True,
          help="Syncora's current price differs from what the ERP received")
if summary["parts_out_of_sync"]:
    st.error("The ERP does not have Syncora's current prices for these parts - check the price_export job.")
    st.dataframe(compare[~compare.in_sync], hide_index=True, use_container_width=True)

# ---------------------------------------------------------------- price list
st.subheader("Price list")
prices = query_df("SELECT * FROM price_list ORDER BY part_id")
prices["status"] = prices.status.map(badge)
prices["capped"] = prices.capped.map({1: "yes", 0: ""})
st.dataframe(
    prices[["part_id", "description", "part_class", "unit_cost", "currency", "fx_rate", "cost_inr", "dealer_margin_pct",
            "dealer_price", "retail_markup_pct", "list_price", "competitor_price", "retail_price", "capped", "status",
            "error_code"]],
    hide_index=True, use_container_width=True,
    column_config={c: st.column_config.NumberColumn(format="₹%.2f")
                   for c in ["cost_inr", "dealer_price", "list_price", "competitor_price", "retail_price"]}
    | {"dealer_margin_pct": st.column_config.NumberColumn("margin %"),
       "retail_markup_pct": st.column_config.NumberColumn("markup %")})

# ---------------------------------------------------------------- exchange rates
st.subheader("Exchange rates (INR per unit)")
rates = query_df("SELECT rate_date, currency, inr_per_unit, source_file FROM exchange_rates "
                 "WHERE rate_date <= ? ORDER BY rate_date", (config.BUSINESS_DATE.isoformat(),))
left, right = st.columns([3, 2])
with left:
    st.altair_chart(line_chart(rates, "rate_date", "inr_per_unit", "currency", ["GBP", "EUR"],
                               ["#257de0", "#f47230"], "Rate date", "INR per unit"), use_container_width=True)
with right:
    st.caption("Latest rates used for pricing")
    st.dataframe(rates.sort_values("rate_date", ascending=False).groupby("currency").head(2),
                 hide_index=True, use_container_width=True)
