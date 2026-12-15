"""Break things: inject a realistic failure, then follow it through logs, product pages and tickets."""
import subprocess
import sys

import streamlit as st

from app_pages.common import flash, show_flash
from syncora import config, scenarios

st.title("Break things")
st.caption("Each scenario changes the data the way the real-world event would and runs the nightly job. "
           "The customer then raises a (vague) ticket - investigate it on the Tickets page. "
           "Reset puts the data back and withdraws the ticket.")
show_flash()

status = scenarios.status().set_index("id")
for s in scenarios.SCENARIOS.values():
    active = bool(status.active[s.id])
    with st.container(border=True):
        text, buttons = st.columns([4, 1])
        with text:
            st.markdown(f"**{s.id}. {s.title}** &nbsp; `{s.feature}` &nbsp; "
                        + ("🔴 **ACTIVE**" if active else "🟢 not active"))
            st.caption(f"What happens: {s.what_happens}  \nWhat the customer sees: {s.symptom}")
        with buttons:
            if st.button("Inject", key=f"inject_{s.id}", disabled=active, icon=":material/bolt:",
                         use_container_width=True):
                with st.spinner(f"Injecting '{s.title}' and running the nightly job ..."):
                    flash(scenarios.inject(s.id), "warning")
                st.rerun()
            if st.button("Reset", key=f"reset_{s.id}", disabled=not active, icon=":material/undo:",
                         use_container_width=True):
                with st.spinner("Resetting and re-running the nightly job ..."):
                    flash(scenarios.reset(s.id))
                st.rerun()

with st.expander("Answer key (spoilers - the AI never sees this)"):
    st.dataframe([{"scenario": f"{s.id}. {s.title}", "root cause type": s.root_cause_type,
                   "what really happened": s.what_happens} for s in scenarios.SCENARIOS.values()],
                 hide_index=True, use_container_width=True)

st.divider()
c1, c2 = st.columns(2)
with c1:
    if st.button("Reset all active scenarios", disabled=not status.active.any()):
        with st.spinner("Resetting ..."):
            messages = scenarios.reset_all()
        flash(" ".join(messages) or "Nothing to reset.")
        st.rerun()
with c2:
    confirm = st.checkbox("I want to rebuild the whole database (all tickets and investigations are lost)")
    if st.button("Rebuild database from seed", disabled=not confirm, type="primary"):
        with st.spinner("Rebuilding ..."):
            done = subprocess.run([sys.executable, str(config.ROOT / "scripts" / "setup_db.py")],
                                  capture_output=True, text=True, cwd=config.ROOT)
        flash("Database rebuilt." if done.returncode == 0 else f"Rebuild failed:\n{done.stderr[-800:]}",
              "success" if done.returncode == 0 else "error")
        st.rerun()
