"""Retail: the dealer's view - what to reorder, what will run out, dead stock, and who nearby has spare stock."""
import streamlit as st

from app_pages.common import badge, show_flash
from syncora import config
from syncora.db import query_df
from syncora.retail import dead_stock, dealer_summary, dealer_view, find_nearby_stock

st.title("Retail - dealer view")
show_flash()

dealers = query_df("SELECT location_id, name, city FROM locations WHERE location_type = 'DEALER' ORDER BY location_id")
names = dict(zip(dealers.location_id, dealers.name + " (" + dealers.city + ")"))
dealer = st.selectbox("Dealer", list(names), format_func=names.get)

summary = dealer_summary().set_index("dealer_id")
if dealer in summary.index:
    s = summary.loc[dealer]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Lines to order", int(s.lines_to_order), border=True)
    c2.metric("Units to order", int(s.units_to_order), border=True)
    c3.metric("High stock-out risk", int(s.high_risk_lines), border=True)
    c4.metric("Dead stock value", f"₹{int(s.dead_stock_value_inr):,}", border=True,
              help=f"Stock with no sale in {config.DEAD_STOCK_DAYS}+ days, valued at cost")

reorder, dead, nearby = st.tabs(["Reorder and stock-out risk", "Dead stock", "Find stock at a nearby dealer"])

with reorder:
    view = dealer_view(dealer)
    st.caption("Risk: HIGH if the stock lasts less than the replenishment lead time, MEDIUM if less than "
               "lead time + one week.")
    view["stockout_risk"] = view.stockout_risk.map(badge)
    st.dataframe(view[["part_id", "description", "on_hand", "on_order", "monthly_forecast", "days_of_cover",
                       "lead_time_days", "stockout_risk", "suggested_qty", "order_from", "note"]],
                 hide_index=True, use_container_width=True,
                 column_config={"monthly_forecast": st.column_config.NumberColumn("forecast / month", format="%.1f"),
                                "days_of_cover": st.column_config.NumberColumn("days of cover", format="%.1f"),
                                "suggested_qty": st.column_config.NumberColumn("suggested order")})

with dead:
    stale = dead_stock(dealer)
    if stale.empty:
        st.success(f"No dead stock: every part on the shelf sold in the last {config.DEAD_STOCK_DAYS} days.")
    else:
        st.caption("Candidates for a transfer to a dealer that sells them, or a return to the warehouse.")
        st.dataframe(stale, hide_index=True, use_container_width=True,
                     column_config={"stock_value_inr": st.column_config.NumberColumn("value (₹)", format="%d")})

with nearby:
    parts = query_df("SELECT part_id, description FROM parts WHERE replaced_by IS NULL ORDER BY part_id")
    labels = dict(zip(parts.part_id, parts.part_id + " - " + parts.description))
    part = st.selectbox("Part the customer needs", list(labels), format_func=labels.get)
    found = find_nearby_stock(part, dealer)
    if found.empty:
        st.info("No other dealer has spare stock of this part - order it through the normal supply chain.")
    else:
        st.caption("Spare = on hand minus what that dealer needs for its own customers (cover demand + safety stock).")
        st.dataframe(found, hide_index=True, use_container_width=True,
                     column_config={"distance_km": st.column_config.NumberColumn("distance (km)")})
        coords = query_df("SELECT location_id, latitude, longitude FROM locations WHERE location_type = 'DEALER'")
        coords = coords[coords.location_id.isin([dealer, *found.dealer_id])]
        coords["size"] = coords.location_id.map(lambda d: 9000 if d == dealer else 6000)
        coords["color"] = coords.location_id.map(lambda d: "#257de0" if d == dealer else "#f47230")
        st.caption("Blue = this dealer, orange = dealers with spare stock")
        st.map(coords, latitude="latitude", longitude="longitude", size="size", color="color", height=320)

st.subheader("All dealers")
st.dataframe(summary.reset_index(), hide_index=True, use_container_width=True,
             column_config={"dead_stock_value_inr": st.column_config.NumberColumn("dead stock (₹)", format="%d")})
