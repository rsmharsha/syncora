"""Syncora - the web app.

    python scripts/setup_db.py      # once, to build the database
    streamlit run app.py

This file only sets up the sidebar and the navigation; each page lives in app_pages/.
All business logic stays in the syncora package - the pages just call it and show the result.
"""
import streamlit as st

from syncora import config
from syncora.db import query_df

st.set_page_config(page_title="Syncora", page_icon="⚙️", layout="wide")

if not config.DB_PATH.exists():
    st.error("Database not found. Run `python scripts/setup_db.py` first, then reload this page.")
    st.stop()

with st.sidebar:
    st.markdown("## ⚙️ Syncora")
    st.caption(f"Aftermarket parts planning for **{config.CUSTOMER}** (fictional)")
    st.caption(f"Business date: **{config.BUSINESS_DATE}**")
    last = query_df("SELECT status, finished_at FROM job_runs WHERE job_name = 'nightly' ORDER BY run_id DESC LIMIT 1")
    if len(last):
        icon = {"SUCCESS": "🟢", "WARNING": "🟠", "FAILED": "🔴"}.get(last.status[0], "🔵")
        st.caption(f"Last nightly run: {icon} {last.status[0]} at {last.finished_at[0]}")
    st.session_state.setdefault("user", "support.engineer")
    st.text_input("Your name (signs approvals and replies)", key="user")

pages = {
    "Overview": [st.Page("app_pages/dashboard.py", title="Dashboard", icon=":material/dashboard:", default=True)],
    "Product": [
        st.Page("app_pages/inventory.py", title="Inventory", icon=":material/inventory_2:"),
        st.Page("app_pages/retail.py", title="Retail", icon=":material/storefront:"),
        st.Page("app_pages/price.py", title="Price", icon=":material/sell:"),
    ],
    "Operations": [
        st.Page("app_pages/logs_jobs.py", title="Logs and jobs", icon=":material/receipt_long:"),
        st.Page("app_pages/break_things.py", title="Break things", icon=":material/bolt:"),
    ],
    "Support": [
        st.Page("app_pages/tickets.py", title="Tickets", icon=":material/support_agent:"),
        st.Page("app_pages/knowledge_base.py", title="Knowledge base", icon=":material/menu_book:"),
    ],
}
st.navigation(pages).run()
