"""Dashboard: is everything healthy, and what needs attention?"""
import streamlit as st

from app_pages.common import badge, bar_chart, show_flash
from syncora import config, health, tickets
from syncora.db import query_df
from syncora.logs import recent_problems
from syncora.pricing import erp_export_status
from syncora.retail import dealer_view

st.title("Dashboard")
st.caption(f"{config.CUSTOMER} · business date {config.BUSINESS_DATE} · the nightly run processes sales up to "
           f"the day before")
show_flash()

# ---------------------------------------------------------------- headline numbers
nightly = query_df("SELECT status, finished_at FROM job_runs WHERE job_name = 'nightly' ORDER BY run_id DESC LIMIT 1")
queue = tickets.list_tickets(open_only=True)
late = int(queue.isin({"BREACHED", "AT RISK"}).any(axis=1).sum()) if len(queue) else 0
view = dealer_view()
erp, _ = erp_export_status()

if len(nightly):
    banner = {"SUCCESS": st.success, "WARNING": st.warning, "FAILED": st.error}.get(nightly.status[0], st.info)
    banner(f"Last nightly run: **{nightly.status[0]}** at {nightly.finished_at[0]}"
           + ("" if nightly.status[0] == "SUCCESS" else " - see the warnings below and the Logs and jobs page."))
else:
    st.info("The nightly job has not run yet - start it on the Logs and jobs page.")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Open tickets", len(queue), f"{late} breached / at risk" if late else "all on track",
          delta_color="inverse" if late else "off", delta_arrow="off", border=True)
c2.metric("Dealer lines to order", int((view.suggested_qty > 0).sum()),
          help="Dealer x part combinations with a suggested order", border=True)
c3.metric("High stock-out risk", int((view.stockout_risk == "HIGH").sum()),
          help="Dealer x part lines whose stock lasts less than the replenishment lead time", border=True)
c4.metric("ERP out of sync", erp["parts_out_of_sync"],
          help=f"Parts whose ERP price differs from Syncora. ERP file last exported {erp['exported_at']}", border=True)

# ---------------------------------------------------------------- data health + open tickets
left, right = st.columns(2)
with left:
    st.subheader("Data health checks")
    checks = health.run_all()
    checks["ok"] = checks.ok.map({True: "✅ OK", False: "❌ Problem"})
    st.dataframe(checks[["ok", "check", "detail"]].rename(columns={"ok": "status"}), hide_index=True,
                 use_container_width=True, column_config={"detail": st.column_config.TextColumn(width="large")})
with right:
    st.subheader("Open tickets")
    if queue.empty:
        st.info("No open tickets.")
    else:
        q = queue[["ticket_id", "priority", "response", "resolution", "subject"]].copy()
        for clock in ("response", "resolution"):
            q[clock] = q[clock].map(badge)
        st.dataframe(q, hide_index=True, use_container_width=True)

st.subheader("Latest warnings and errors")
problems = recent_problems(10)
if problems.empty:
    st.success("No warnings or errors logged.")
else:
    problems["level"] = problems.level.map(badge)
    st.dataframe(problems[["logged_at", "job_name", "level", "error_code", "message"]], hide_index=True,
                 use_container_width=True)

# ---------------------------------------------------------------- demand seasonality
st.subheader("Dealer sales per month")
st.caption("All parts, all dealers. Construction slows in the monsoon (Jun-Sep), so parts demand dips - "
           "which is why the forecast applies a seasonality factor.")
monthly = query_df("SELECT SUBSTR(sale_date, 1, 7) AS month, SUM(qty) AS units FROM sales GROUP BY month ORDER BY month")
st.altair_chart(bar_chart(monthly, "month", "units", "Month", "Units sold"), use_container_width=True)
