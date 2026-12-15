"""Inventory: forecasts and suggested orders across the network (dealer -> regional -> central)."""
import streamlit as st

from app_pages.common import DEALER_COLORS, line_chart, show_flash
from syncora import config
from syncora.db import query_df
from syncora.inventory import seasonality_factor

st.title("Inventory planning")
st.caption("Forecast = average monthly sales of the last 3 full months x seasonality. "
           "Suggested order = demand over lead time + review week + safety stock + children's orders "
           "- on hand - on order, never negative, rounded UP to the pack size.")
show_flash()

recs = query_df("""
    SELECT r.part_id, p.description, r.location_id, l.name AS location, r.location_type, r.order_from,
           r.avg_monthly_sales, r.seasonality_factor, r.monthly_forecast, r.lead_time_days, r.cover_demand,
           r.safety_stock, r.child_orders, r.on_hand, r.on_order, r.net_need, r.pack_size, r.suggested_qty,
           r.note, r.data_as_of
    FROM recommendations r JOIN parts p ON p.part_id = r.part_id JOIN locations l ON l.location_id = r.location_id
    ORDER BY CASE r.location_type WHEN 'CENTRAL' THEN 0 WHEN 'REGIONAL' THEN 1 ELSE 2 END, r.location_id, r.part_id""")
if recs.empty:
    st.warning("No recommendations yet - run the nightly job on the Logs and jobs page.")
    st.stop()

c1, c2, c3, c4 = st.columns(4)
central = recs[recs.location_type == "CENTRAL"]
c1.metric("Units to buy from suppliers", f"{int(central.suggested_qty.sum()):,}", border=True,
          help="Suggested orders of the central warehouse - the only orders placed with suppliers")
c2.metric("Dealer lines to order", int(((recs.location_type == "DEALER") & (recs.suggested_qty > 0)).sum()),
          border=True)
c3.metric("Seasonality factor", f"{seasonality_factor(config.BUSINESS_DATE):.3f}", border=True,
          help="Next month's seasonal index / the average index of the 3 history months")
c4.metric("Sales data as of", recs.data_as_of.max(), border=True)

# ---------------------------------------------------------------- all recommendations
st.subheader("Suggested orders")
f1, f2 = st.columns([2, 3])
level = f1.segmented_control("Level", ["All", "CENTRAL", "REGIONAL", "DEALER"], default="All")
only_orders = f2.toggle("Only lines with a suggested order", value=False)
table = recs if level in (None, "All") else recs[recs.location_type == level]
if only_orders:
    table = table[table.suggested_qty > 0]
st.dataframe(
    table[["location_id", "location_type", "part_id", "description", "monthly_forecast", "on_hand", "on_order",
           "safety_stock", "child_orders", "net_need", "pack_size", "suggested_qty", "order_from", "note"]],
    hide_index=True, use_container_width=True,
    column_config={"monthly_forecast": st.column_config.NumberColumn("forecast / month", format="%.1f"),
                   "safety_stock": st.column_config.NumberColumn(format="%.1f"),
                   "net_need": st.column_config.NumberColumn(format="%.1f"),
                   "suggested_qty": st.column_config.NumberColumn("suggested", help="rounded up to pack size")})

# ---------------------------------------------------------------- one part through the network
st.subheader("Follow one part through the network")
parts = recs[["part_id", "description"]].drop_duplicates()
part = st.selectbox("Part", parts.part_id, format_func=lambda p: f"{p} - {parts.set_index('part_id').description[p]}")
chain = recs[recs.part_id == part]
st.dataframe(chain[["location_id", "location_type", "order_from", "monthly_forecast", "lead_time_days", "cover_demand",
                    "safety_stock", "child_orders", "on_hand", "on_order", "net_need", "pack_size", "suggested_qty"]],
             hide_index=True, use_container_width=True,
             column_config={c: st.column_config.NumberColumn(format="%.1f")
                            for c in ["monthly_forecast", "cover_demand", "safety_stock", "net_need"]})

row = st.selectbox("Explain the calculation for", chain.location_id)
r = chain.set_index("location_id").loc[row]
daily = r.monthly_forecast / 30
forecast_formula = (f"avg monthly sales {r.avg_monthly_sales:.1f} x seasonality {r.seasonality_factor:.3f}"
                    if r.location_type == "DEALER" else "sum of the forecasts of the locations it supplies")
with st.container(border=True):
    st.markdown(f"""
**{part} at {row}** ({r.location_type.lower()}, orders from {r.order_from})

| Step | Formula | Value |
|---|---|---|
| Forecast | {forecast_formula} | **{r.monthly_forecast:.1f}** / month |
| Daily demand | forecast / 30 | {daily:.2f} |
| Cover demand | daily x (lead {r.lead_time_days:.0f} + review {config.REVIEW_PERIOD_DAYS} days) | {r.cover_demand:.1f} |
| Safety stock | daily x lead {r.lead_time_days:.0f} x {config.SAFETY_FACTOR} | {r.safety_stock:.1f} |
| Children's orders | suggested orders of the locations it supplies | {r.child_orders:.0f} |
| Net need | cover + safety + children - on hand {r.on_hand:.0f} - on order {r.on_order:.0f} | {r.net_need:.1f} |
| **Suggested order** | net need rounded UP to pack size {r.pack_size:.0f}, never below 0 | **{r.suggested_qty:.0f}** |
""")
    if isinstance(r.note, str) and r.note:
        st.info(r.note)

# ---------------------------------------------------------------- sales history of the part
monthly = query_df("SELECT SUBSTR(sale_date, 1, 7) AS month, location_id AS dealer, SUM(qty) AS units FROM sales "
                   "WHERE part_id = ? GROUP BY month, dealer ORDER BY month", (part,))
if monthly.empty:
    st.info(f"No sales history for {part}.")
else:
    st.caption(f"Monthly sales of {part} by dealer")
    st.altair_chart(line_chart(monthly, "month", "units", "dealer", list(DEALER_COLORS), list(DEALER_COLORS.values()),
                               "Month", "Units sold"), use_container_width=True)
