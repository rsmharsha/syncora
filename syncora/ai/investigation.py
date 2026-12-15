"""Run an AI investigation on a ticket, then let a human approve or reject the proposal.

    run_investigation(ticket_id)
        1. Triage agent       -> sets priority + feature on the ticket (SLA deadlines recalculated)
        2. Investigator agent -> collects evidence with the read-only tools
        3. RCA agent          -> root cause, CUSTOMER_DATA or PLATFORM_BUG
        4. Resolver agent     -> one fix from the catalogue + the customer reply
        5. Python validates the proposal against live data and writes a preview of the exact change.
           If validation refuses it, the Resolver gets one retry with the reason.
        Status AWAITING_APPROVAL. Nothing has been changed and nothing sent to the customer.

    approve(investigation_id, approver)
        data fix      -> fixes.apply(): change + re-run nightly jobs + verify;
                         if verified, the ticket is Resolved and the reply is sent
        platform bug  -> engineering bug report + reply; the ticket stays open until engineering ships a fix
        then (if resolved or escalated) knowledge.py writes the RCA report, runbook and KB article
    reject(investigation_id, approver, reason)

The agents run one after another, orchestrated by this plain code (no agent decides which agent
runs next) - so the flow is predictable, and every step is stored in `investigations` for the UI.
"""
import json
from datetime import datetime
from typing import Callable

from agents import Runner
from agents.items import ToolCallItem, ToolCallOutputItem
from agents.models import get_default_model

from syncora import config, fixes, knowledge, tickets
from syncora.ai import roles
from syncora.db import connect

ACK_TEMPLATE = ("Hi {name},\n\nThanks for reporting this. An engineer is investigating now and we will update "
                "you as soon as we know more.\n\nSyncora Support")


class InvestigationError(ValueError):
    pass


# ------------------------------------------------------------------ storage helpers

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _save(investigation_id: int, **fields) -> None:
    assignments = ", ".join(f"{column} = ?" for column in fields)
    with connect() as conn:
        conn.execute(f"UPDATE investigations SET {assignments} WHERE investigation_id = ?",
                     (*fields.values(), investigation_id))


def get_investigation(investigation_id: int) -> dict:
    with connect(read_only=True) as conn:
        row = conn.execute("SELECT * FROM investigations WHERE investigation_id = ?", (investigation_id,)).fetchone()
    if row is None:
        raise InvestigationError(f"Investigation {investigation_id} does not exist.")
    inv = dict(row)
    for column in ("triage", "findings", "root_cause", "proposal", "steps", "verification"):
        inv[column] = json.loads(inv[column]) if inv[column] else None
    return inv


def latest_investigation(ticket_id: str) -> dict | None:
    with connect(read_only=True) as conn:
        row = conn.execute("SELECT MAX(investigation_id) FROM investigations WHERE ticket_id = ?",
                           (ticket_id,)).fetchone()
    return get_investigation(row[0]) if row[0] else None


# ------------------------------------------------------------------ running the agents

def ticket_brief(ticket: dict) -> str:
    """What the agents see: the customer's words only (never the demo's scenario_id)."""
    events = tickets.ticket_events(ticket["ticket_id"])
    follow_ups = "".join(f"\n\nCustomer follow-up {e['at']}:\n{e['body']}"
                         for _, e in events[events.kind == "CUSTOMER"].iterrows())
    return (f"Ticket {ticket['ticket_id']} raised {ticket['created_at']} by {ticket['reporter']} "
            f"({ticket['customer']}). Current priority: {ticket['priority']}.\n"
            f"Subject: {ticket['subject']}\n\n{ticket['description']}{follow_ups}")


def _run_agent(agent, prompt: str, steps: list, usage: dict, max_turns: int = 6):
    """Run one agent, record its tool calls and final answer in `steps`, return its typed output."""
    result = Runner.run_sync(agent, prompt, max_turns=max_turns)
    calls = {}   # call_id -> step, so each tool result is stored next to the call that produced it
    for item in result.new_items:
        if isinstance(item, ToolCallItem):
            raw = item.raw_item
            step = {"agent": agent.name, "kind": "tool_call", "tool": getattr(raw, "name", "?"),
                    "content": getattr(raw, "arguments", ""), "result": None}
            steps.append(step)
            calls[getattr(raw, "call_id", None)] = step
        elif isinstance(item, ToolCallOutputItem):
            raw = item.raw_item
            call_id = raw.get("call_id") if isinstance(raw, dict) else getattr(raw, "call_id", None)
            if call_id in calls:
                calls[call_id]["result"] = str(item.output)[:2000]
    output = result.final_output
    steps.append({"agent": agent.name, "kind": "output", "content": output.model_dump()})
    usage["tokens"] += result.context_wrapper.usage.total_tokens
    return output


def _proposal_problem(resolution: roles.Resolution, root_cause: roles.RootCause) -> str | None:
    """Python's check of the Resolver's proposal. Returns the reason it is refused, or None."""
    is_bug = root_cause.root_cause_type == "PLATFORM_BUG"
    if is_bug != (resolution.fix_id == "ESCALATE_TO_ENGINEERING"):
        return "a PLATFORM_BUG must be escalated to engineering, and only a PLATFORM_BUG may be escalated."
    if is_bug and resolution.bug_report is None:
        return "ESCALATE_TO_ENGINEERING needs a bug_report."
    try:
        fixes.preview(resolution.fix_id, {p.name: p.value for p in resolution.params})
    except fixes.FixError as e:
        return str(e)
    return None


def run_investigation(ticket_id: str, progress: Callable[[str], None] = lambda message: None) -> int:
    """Run the four agents on a ticket. Returns the investigation id (status AWAITING_APPROVAL or FAILED)."""
    roles.check_api_key()
    ticket = tickets.get_ticket(ticket_id)
    if ticket["status"] in ("Resolved", "Closed"):
        raise InvestigationError(f"{ticket_id} is {ticket['status']} - nothing to investigate.")

    with connect() as conn:   # an older proposal that was never decided is replaced by this run
        conn.execute("UPDATE investigations SET status = 'REJECTED', decision_note = 'Superseded by a new run' "
                     "WHERE ticket_id = ? AND status = 'AWAITING_APPROVAL'", (ticket_id,))
        inv_id = conn.execute("INSERT INTO investigations (ticket_id, started_at, status, model) "
                              "VALUES (?, ?, 'RUNNING', ?)",
                              (ticket_id, _now(), roles.model_name() or get_default_model())).lastrowid
    team, steps, usage = roles.build_agents(), [], {"tokens": 0}
    brief = ticket_brief(ticket)
    try:
        progress("Triage agent is reading the ticket ...")
        triage = _run_agent(team["triage"], brief, steps, usage)
        tickets.triage(ticket_id, triage.priority, triage.feature, triage.reason, author="AI triage agent")
        if ticket["status"] == "New":   # fixed template, not AI text: stops the first-response clock
            tickets.change_status(ticket_id, "Investigating", author="Support (auto-acknowledgement)",
                                  reply_text=ACK_TEMPLATE.format(name=ticket["reporter"].split()[0]))
        _save(inv_id, triage=triage.model_dump_json(), steps=json.dumps(steps))
        progress(f"Triage: {triage.priority} / {triage.feature} - {triage.reason}")

        progress("Investigator agent is gathering evidence with read-only tools ...")
        findings = _run_agent(team["investigator"], f"{brief}\n\nTriage: {triage.model_dump_json()}",
                              steps, usage, max_turns=config.AI_MAX_TOOL_TURNS)
        _save(inv_id, findings=findings.model_dump_json(), steps=json.dumps(steps))
        progress(f"Investigator: {findings.summary}")

        progress("RCA agent is deciding the root cause ...")
        root_cause = _run_agent(team["rca"], f"{brief}\n\nEvidence:\n{findings.model_dump_json(indent=1)}",
                                steps, usage)
        _save(inv_id, root_cause=root_cause.model_dump_json(), steps=json.dumps(steps))
        progress(f"RCA: {root_cause.root_cause_type} - {root_cause.root_cause}")

        progress("Resolver agent is proposing a fix and a customer reply ...")
        prompt = (f"{brief}\n\nRoot cause:\n{root_cause.model_dump_json(indent=1)}\n\n"
                  f"Evidence:\n{findings.model_dump_json(indent=1)}")
        for attempt in (1, 2):
            resolution = _run_agent(team["resolver"], prompt, steps, usage)
            problem = _proposal_problem(resolution, root_cause)
            if problem is None:
                break
            steps.append({"agent": "Platform validation", "kind": "refused", "content": problem})
            prompt += f"\n\nYour previous proposal was refused by the platform's validation: {problem}\nPropose again."
        if problem is not None:
            raise InvestigationError(f"Resolver proposal refused twice: {problem}")

        preview = fixes.preview(resolution.fix_id, {p.name: p.value for p in resolution.params})
        _save(inv_id, proposal=resolution.model_dump_json(), fix_preview=preview, steps=json.dumps(steps),
              tokens_used=usage["tokens"], status="AWAITING_APPROVAL", finished_at=_now())
        tickets.add_note(ticket_id, f"AI investigation #{inv_id}: {root_cause.root_cause_type} - "
                         f"{root_cause.root_cause}\nProposed fix: {resolution.fix_id} - {preview}\n"
                         f"Awaiting human approval.", author="AI investigation")
        progress(f"Proposed fix: {resolution.fix_id} - {preview}")
    except Exception as e:   # store the failure so the UI can show it, then re-raise for the caller
        _save(inv_id, status="FAILED", error=f"{type(e).__name__}: {e}", steps=json.dumps(steps),
              tokens_used=usage["tokens"], finished_at=_now())
        tickets.add_note(ticket_id, f"AI investigation #{inv_id} failed: {e}", author="AI investigation")
        raise
    return inv_id


# ------------------------------------------------------------------ the human decision

def _pending(investigation_id: int) -> dict:
    inv = get_investigation(investigation_id)
    if inv["status"] != "AWAITING_APPROVAL":
        raise InvestigationError(f"Investigation {investigation_id} is {inv['status']}, not awaiting approval.")
    if tickets.get_ticket(inv["ticket_id"])["status"] == "Closed":
        raise InvestigationError(f"{inv['ticket_id']} is already Closed.")
    return inv


def approve(investigation_id: int, approver: str, customer_reply: str | None = None) -> dict:
    """A human approved the proposal (optionally editing the reply). Plain Python does the rest."""
    inv = _pending(investigation_id)
    ticket_id, proposal, root_cause = inv["ticket_id"], inv["proposal"], inv["root_cause"]
    reply = customer_reply or proposal["customer_reply"]
    fix_id, params = proposal["fix_id"], {p["name"]: p["value"] for p in proposal["params"]}
    decided = dict(decided_by=approver, decided_at=_now())

    if fix_id == "ESCALATE_TO_ENGINEERING":
        path = knowledge.write_bug_report(tickets.get_ticket(ticket_id), root_cause, inv["findings"],
                                          proposal["bug_report"], approver)
        shown = path.relative_to(config.ROOT) if path.is_relative_to(config.ROOT) else path
        tickets.add_note(ticket_id, f"Platform bug escalated to engineering. Bug report: {shown}", author=approver)
        tickets.reply(ticket_id, reply, author=approver)
        result = {"ok": True, "detail": f"Bug report written: {shown}", "bug_report": str(shown)}
        status = "ESCALATED"
    else:
        if fix_id == "NO_FIX_NEEDED":
            result = {"ok": True, "detail": "No data change needed."}
        else:
            result = fixes.apply(fix_id, params, approved_by=approver)
        if result["ok"]:
            tickets.change_status(
                ticket_id, "Resolved", reply_text=reply, root_cause_type=root_cause["root_cause_type"],
                author=approver,
                resolution_note=f"{root_cause['root_cause']} Fix {fix_id}: {inv['fix_preview']} "
                                f"Verified: {result['detail']}")
            status = "RESOLVED"
        else:
            tickets.add_note(ticket_id, f"Fix {fix_id} was applied but verification FAILED: {result['detail']} "
                             f"The customer reply was NOT sent.", author="System")
            status = "VERIFY_FAILED"
    _save(investigation_id, status=status, verification=json.dumps(result), **decided)

    if status in ("RESOLVED", "ESCALATED"):   # only approved AND successful work becomes knowledge
        result["docs"] = _write_docs(investigation_id, ticket_id)
        _save(investigation_id, verification=json.dumps(result))   # keep the doc paths with the result
    return result


def _write_docs(investigation_id: int, ticket_id: str) -> dict:
    """RCA report + runbook + KB article. A documentation problem must never undo the fix, so it is caught."""
    try:
        docs = knowledge.document_investigation(get_investigation(investigation_id))
        tickets.add_note(ticket_id, "Documentation written: " + ", ".join(f"{k} {v}" for k, v in docs.items()),
                         author="System")
        return docs
    except Exception as e:
        tickets.add_note(ticket_id, f"Writing documentation failed: {e}", author="System")
        return {"error": str(e)}


def reject(investigation_id: int, approver: str, reason: str) -> None:
    ticket_id = _pending(investigation_id)["ticket_id"]
    _save(investigation_id, status="REJECTED", decision_note=reason, decided_by=approver, decided_at=_now())
    tickets.add_note(ticket_id, f"AI proposal #{investigation_id} rejected by {approver}: {reason}", author=approver)
