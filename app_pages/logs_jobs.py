"""Logs and jobs: what the nightly job did, every log line with its error code, and master data changes."""
import json

import streamlit as st

from app_pages.common import badge, flash, show_flash
from syncora import config
from syncora.db import query_df
from syncora.errors import ERROR_CODES
from syncora.jobs import run_nightly
from syncora.masterdata import recent_changes

st.title("Logs and jobs")
show_flash()

left, right = st.columns([3, 2])
with left:
    st.caption("Nightly sequence: import_files -> planning -> pricing -> price_export. "
               "Each step writes one row to job_runs and detailed lines to app_logs.")
with right:
    if st.button("Run the nightly job now", icon=":material/play_arrow:", type="primary"):
        with st.spinner("Running import -> planning -> pricing -> price export ..."):
            results = run_nightly()
        flash("Nightly job finished: " + ", ".join(f"{job} {status}" for job, status in results.items()),
              "success" if set(results.values()) == {"SUCCESS"} else "warning")
        st.rerun()

waiting = sorted(p.name for p in config.INBOUND_DIR.glob("*.csv")) if config.INBOUND_DIR.exists() else []
st.caption(f"Files waiting in data/inbound: {', '.join(waiting) if waiting else 'none'}")

runs_tab, logs_tab, changes_tab, codes_tab = st.tabs(["Job runs", "Application logs", "Master data changes",
                                                      "Error codes"])

with runs_tab:
    runs = query_df("SELECT * FROM job_runs ORDER BY run_id DESC LIMIT 50")
    runs["status"] = runs.status.map(badge)
    st.dataframe(runs[["run_id", "job_name", "status", "started_at", "finished_at", "rows_read", "rows_loaded",
                       "rows_rejected", "error_code", "message"]], hide_index=True, use_container_width=True)

with logs_tab:
    f1, f2, f3, f4 = st.columns(4)
    levels = f1.multiselect("Level", ["INFO", "WARN", "ERROR"], default=["WARN", "ERROR"])
    jobs = query_df("SELECT DISTINCT job_name FROM app_logs ORDER BY job_name").job_name.tolist()
    job = f2.selectbox("Job", ["(all)", *jobs])
    code = f3.selectbox("Error code", ["(all)", *ERROR_CODES])
    text = f4.text_input("Message contains")
    sql, params = "SELECT * FROM app_logs WHERE 1 = 1", []
    if levels:
        sql += f" AND level IN ({','.join('?' * len(levels))})"
        params += levels
    if job != "(all)":
        sql += " AND job_name = ?"
        params.append(job)
    if code != "(all)":
        sql += " AND error_code = ?"
        params.append(code)
    if text:
        sql += " AND message LIKE ?"
        params.append(f"%{text}%")
    logs = query_df(sql + " ORDER BY log_id DESC LIMIT 300", tuple(params))
    st.caption(f"{len(logs)} line(s), newest first")
    shown = logs.assign(level=logs.level.map(badge))
    st.dataframe(shown[["log_id", "logged_at", "run_id", "job_name", "level", "error_code", "message"]],
                 hide_index=True, use_container_width=True)
    with_details = logs[logs.details.notna()]
    if len(with_details):
        pick = st.selectbox("Show the details of log line", with_details.log_id,
                            format_func=lambda i: f"#{i} - {with_details.set_index('log_id').message[i][:90]}")
        details = with_details.set_index("log_id").details[pick]
        try:
            st.json(json.loads(details))
        except json.JSONDecodeError:
            st.code(details)

with changes_tab:
    st.caption("Every master data change: who changed which field, from what, to what - the first place to look "
               "when numbers change overnight.")
    st.dataframe(recent_changes(100), hide_index=True, use_container_width=True)

with codes_tab:
    st.dataframe([{"code": c, "meaning": m} for c, m in ERROR_CODES.items()], hide_index=True,
                 use_container_width=True)
