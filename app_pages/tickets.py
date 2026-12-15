"""Tickets: the support queue, SLA clocks, the AI investigation and the human approval."""
import json

import streamlit as st

from app_pages.common import PRIORITY_BADGES, badge, current_user, flash, show_flash
from syncora import tickets
from syncora.ai import investigation as ai
from syncora.tickets import TicketError

st.title("Support tickets")
show_flash()

queue = tickets.list_tickets()
if queue.empty:
    st.info("No tickets yet - inject a failure on the Break things page.")
    st.stop()


def clock_label(state, minutes) -> str:
    left = tickets.format_minutes(minutes)
    return f"{badge(state)} · {left}" if left else badge(state)


# ---------------------------------------------------------------- the queue
open_only = st.toggle("Open tickets only", value=True)
shown = queue[queue.status.isin(tickets.OPEN_STATUSES)] if open_only else queue
if shown.empty:
    st.success("No open tickets.")
    shown = queue
table = shown.assign(priority=shown.priority.map(PRIORITY_BADGES),
                     response=[clock_label(s, m) for s, m in zip(shown.response, shown.response_min_left)],
                     resolution=[clock_label(s, m) for s, m in zip(shown.resolution, shown.resolution_min_left)])
st.dataframe(table[["ticket_id", "priority", "status", "response", "resolution", "subject", "feature", "reporter"]],
             hide_index=True, use_container_width=True)

labels = dict(zip(shown.ticket_id, shown.ticket_id + "  " + shown.priority + "  " + shown.subject))
ticket_id = st.selectbox("Open ticket", list(labels), format_func=labels.get)
t = tickets.get_ticket(ticket_id)

st.divider()
st.subheader(f"{t['ticket_id']} · {t['subject']}")
st.caption(f"{PRIORITY_BADGES[t['priority']]} · **{t['status']}** · feature {t['feature'] or 'not triaged yet'} · "
           f"raised {t['created_at']} by {t['reporter']} ({t['customer']})")


@st.fragment(run_every="30s")
def sla_clocks(ticket_id: str) -> None:
    """Re-drawn every 30 seconds so the countdown stays live."""
    ticket = tickets.get_ticket(ticket_id)
    sla = tickets.sla_status(ticket)
    c1, c2 = st.columns(2)
    for col, clock, due in [(c1, "response", "response_due"), (c2, "resolution", "resolution_due")]:
        with col.container(border=True):
            st.markdown(f"**{'First response' if clock == 'response' else 'Resolution'} SLA** · due {ticket[due]}")
            st.markdown(f"### {clock_label(sla[clock], sla[f'{clock}_min_left'])}")


sla_clocks(ticket_id)

# ---------------------------------------------------------------- conversation + manual actions
talk, act = st.columns([3, 2])
with talk:
    st.markdown("**Conversation**")
    with st.chat_message("user", avatar="🧑‍🔧"):
        st.markdown(f"**{t['reporter']}** · {t['created_at']}\n\n{t['description']}")
    events = tickets.ticket_events(ticket_id)
    for _, e in events[events.kind.isin(["REPLY", "CUSTOMER"])].iterrows():
        role, avatar = ("user", "🧑‍🔧") if e["kind"] == "CUSTOMER" else ("assistant", "🎧")
        with st.chat_message(role, avatar=avatar):
            st.markdown(f"**{e['author']}** · {e['at']}\n\n{e['body']}")
    with st.expander("Full ticket history (status changes, triage, internal notes)"):
        st.dataframe(events, hide_index=True, use_container_width=True)

with act:
    st.markdown("**Work the ticket by hand**")
    next_statuses = tickets.NEXT_STATUSES[t["status"]]
    with st.form(f"status_{ticket_id}", clear_on_submit=True):
        new_status = st.selectbox("Move to", next_statuses, disabled=not next_statuses)
        reply_text = st.text_area("Reply to the customer", help="Required for 'Waiting on customer'")
        note = st.text_input("Resolution note", help="Required for 'Resolved'")
        cause = st.selectbox("Root cause type", ["", *tickets.ROOT_CAUSE_TYPES])
        if st.form_submit_button("Update ticket", disabled=not next_statuses):
            try:
                tickets.change_status(ticket_id, new_status, reply_text=reply_text or None,
                                      resolution_note=note or None, root_cause_type=cause or None,
                                      author=current_user())
                flash(f"{ticket_id} moved to {new_status}.")
                st.rerun()
            except TicketError as e:
                st.error(str(e))
    with st.expander("Add an internal note / simulate a customer message"):
        text = st.text_area("Text", key=f"text_{ticket_id}")
        n1, n2 = st.columns(2)
        if n1.button("Internal note", disabled=not text, key=f"note_{ticket_id}"):
            tickets.add_note(ticket_id, text, author=current_user())
            st.rerun()
        if n2.button("As customer", disabled=not text, key=f"cust_{ticket_id}",
                     help="Pretend the customer answered (a waiting ticket goes back to Investigating)"):
            tickets.customer_reply(ticket_id, text)
            st.rerun()

# ---------------------------------------------------------------- AI investigation
st.divider()
st.subheader(":material/smart_toy: AI investigation")
st.caption("Triage -> Investigator (read-only tools) -> RCA -> Resolver. The agents only read and propose: "
           "nothing changes and nothing is sent until you approve.")

inv = ai.latest_investigation(ticket_id)
can_run = t["status"] not in ("Resolved", "Closed")
if st.button("Run AI investigation" if not inv else "Run a new AI investigation", disabled=not can_run,
             type="secondary" if inv else "primary", icon=":material/smart_toy:", key=f"run_{ticket_id}"):
    with st.status("Four agents are working on the ticket ...", expanded=True) as box:
        try:
            inv_id = ai.run_investigation(ticket_id, progress=box.write)
            box.update(label="Investigation finished", state="complete")
            flash(f"Investigation #{inv_id} finished - review the proposal and approve or reject it.", "info")
            st.rerun()
        except Exception as e:      # shown on the page; the failure is also stored on the investigation
            box.update(label="Investigation failed", state="error")
            st.error(f"{type(e).__name__}: {e}")
            inv = ai.latest_investigation(ticket_id)

if not inv:
    st.stop()

st.markdown(f"**Investigation #{inv['investigation_id']}** · {badge(inv['status'])} · model `{inv['model']}` · "
            f"{inv['tokens_used'] or 0:,} tokens · started {inv['started_at']}")
if inv["error"]:
    st.error(inv["error"])

steps = inv["steps"] or []
with st.expander(f"Agent steps - {sum(s['kind'] == 'tool_call' for s in steps)} read-only tool calls"):
    for step in steps:
        if step["kind"] == "tool_call":
            st.markdown(f"**{step['agent']}** → `{step['tool']}`")
            try:
                st.code(json.dumps(json.loads(step["content"] or "{}"), indent=1), language="json")
            except json.JSONDecodeError:
                st.code(step["content"])
            st.code((step.get("result") or "(no result)")[:1500], language="text")
        elif step["kind"] == "refused":
            st.warning(f"Platform validation refused the proposal: {step['content']}")
        else:
            st.markdown(f"✅ **{step['agent']}** returned its answer")

triage, findings, rc, proposal = inv["triage"], inv["findings"], inv["root_cause"], inv["proposal"]
if triage:
    st.markdown(f"**Triage** · {PRIORITY_BADGES[triage['priority']]} · {triage['feature']} · {triage['reason']}")
if findings:
    with st.container(border=True):
        st.markdown(f"**Findings** · {findings['summary']}")
        for e in findings["evidence"]:
            st.markdown(f"- {e['finding']}  \n  <small>source: `{e['source'][:160]}`</small>", unsafe_allow_html=True)
if rc:
    with st.container(border=True):
        st.markdown(f"**Root cause** · {badge(rc['root_cause_type'])} · confidence {rc['confidence']} · "
                    f"error code `{rc.get('error_code', '-')}`")
        st.markdown(rc["root_cause"])
        st.caption(f"Why this type: {rc['type_reasoning']}")
if proposal:
    params = {p["name"]: p["value"] for p in proposal["params"]}
    with st.container(border=True):
        st.markdown(f"**Proposed fix** · `{proposal['fix_id']}` " + (f"`{json.dumps(params)}`" if params else ""))
        st.markdown(proposal["fix_summary"])
        st.info(f"**Exact change** (checked against live data by the platform, not written by the AI): "
                f"{inv['fix_preview']}")
        st.caption(f"Prevention: {proposal['prevention']}")
        if proposal.get("bug_report"):
            bug = proposal["bug_report"]
            st.markdown(f"**Bug report for engineering:** {bug['title']}")
            st.caption(f"Expected: {bug['expected']}  \nActual: {bug['actual']}  \nWorkaround: {bug['workaround']}")

# ---------------------------------------------------------------- the human decision
if inv["status"] == "AWAITING_APPROVAL":
    st.markdown("#### Your decision")
    reply = st.text_area("Customer reply - edit it before approving if you like", value=proposal["customer_reply"],
                         height=220, key=f"reply_{inv['investigation_id']}")
    escalate = proposal["fix_id"] == "ESCALATE_TO_ENGINEERING"
    a, r = st.columns(2)
    with a:
        label = ("Approve: write the bug report and send the reply" if escalate
                 else "Approve: apply the fix, re-run, verify, send the reply")
        if st.button(label, type="primary", icon=":material/check:", key=f"approve_{inv['investigation_id']}",
                     use_container_width=True):
            with st.spinner("Applying the fix, re-running the nightly jobs and verifying ..."):
                try:
                    result = ai.approve(inv["investigation_id"], current_user(), customer_reply=reply)
                    docs = ", ".join(f"{k}: {v}" for k, v in result.get("docs", {}).items())
                    flash(f"{'Verified' if result['ok'] else 'Verification FAILED'}: {result['detail']}"
                          + (f"  \nDocumentation written - {docs}" if docs else ""),
                          "success" if result["ok"] else "error")
                    st.rerun()
                except Exception as e:
                    st.error(f"{type(e).__name__}: {e}")
    with r:
        reason = st.text_input("Reason for rejecting", key=f"reason_{inv['investigation_id']}")
        if st.button("Reject", icon=":material/close:", disabled=not reason, key=f"reject_{inv['investigation_id']}",
                     use_container_width=True):
            ai.reject(inv["investigation_id"], current_user(), reason)
            flash(f"Proposal #{inv['investigation_id']} rejected.", "info")
            st.rerun()
elif inv["decided_by"]:
    result = inv["verification"] or {}
    verdict = st.success if inv["status"] in ("RESOLVED", "ESCALATED") else st.error
    verdict(f"{badge(inv['status'])} by {inv['decided_by']} at {inv['decided_at']}"
            + (f" - {result.get('detail')}" if result.get("detail") else "")
            + (f"  \nReason: {inv['decision_note']}" if inv["decision_note"] else ""))
    for doc, where in (result.get("docs") or {}).items():
        st.caption(f"📄 {doc}: {where}")
