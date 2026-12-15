"""Support tickets: priorities, SLA clocks and the status flow.

Status flow - any other move is refused:

    New --> Investigating --> Resolved --> Closed
                 ^    |          |
                 |    v          |  (customer says "still broken": reopen)
       Waiting on customer       +--> Investigating

SLA (config.SLA_HOURS) - two clocks start when the ticket is created:
  * first response: stops at the first reply sent to the customer
  * resolution:     stops when the ticket is Resolved
The resolution clock pauses while the ticket is "Waiting on customer";
the time spent waiting is added to resolution_due when the customer answers.

Every change is written to ticket_events, so a ticket's full history can be
shown - and an SLA dispute can be settled from the audit trail.

Command line:
    python -m syncora.tickets              # the ticket queue with SLA status
    python -m syncora.tickets TCK-1002     # one ticket with its history
"""
import sys
from datetime import datetime, timedelta

import pandas as pd

from syncora import config
from syncora.db import connect, query_df

# Used by people (and later the triage agent) to pick a priority.
PRIORITIES = {
    "P1": "Critical - wrong data is live for dealers or customers, or the business cannot work "
          "(e.g. wrong prices sent to the ERP). No workaround.",
    "P2": "High - a core feature gives wrong results for many parts or locations "
          "(e.g. suggested orders wrong across dealers). Workaround is hard.",
    "P3": "Medium - one part, dealer or feature is affected, or a reasonable workaround exists.",
    "P4": "Low - question, how-to or enhancement request. No business impact.",
}
FEATURES = ["Inventory", "Retail", "Price", "Platform"]
ROOT_CAUSE_TYPES = ["CUSTOMER_DATA", "PLATFORM_BUG", "QUESTION"]

STATUSES = ["New", "Investigating", "Waiting on customer", "Resolved", "Closed"]
OPEN_STATUSES = ["New", "Investigating", "Waiting on customer"]
NEXT_STATUSES = {
    "New":                 ["Investigating"],
    "Investigating":       ["Waiting on customer", "Resolved"],
    "Waiting on customer": ["Investigating", "Resolved"],
    "Resolved":            ["Closed", "Investigating"],
    "Closed":              [],                       # final
}

TIME_FMT = "%Y-%m-%d %H:%M:%S"


class TicketError(ValueError):
    """Raised when an action breaks the ticket rules (e.g. an illegal status change)."""


# ------------------------------------------------------------------ small helpers

def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _ts(dt: datetime | None) -> str | None:
    return dt.strftime(TIME_FMT) if dt else None


def _dt(text: str | None) -> datetime | None:
    if text is None or pd.isna(text):        # NULL comes back as None or NaN depending on pandas
        return None
    return datetime.strptime(text, TIME_FMT)


def _event(conn, ticket_id: str, at: datetime, author: str, kind: str, body: str) -> None:
    conn.execute("INSERT INTO ticket_events (ticket_id, at, author, kind, body) VALUES (?, ?, ?, ?, ?)",
                 (ticket_id, _ts(at), author, kind, body))


def _load(conn, ticket_id: str) -> dict:
    row = conn.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
    if row is None:
        raise TicketError(f"Ticket {ticket_id} does not exist.")
    return dict(row)


def _send_reply(conn, ticket: dict, text: str, at: datetime, author: str) -> None:
    """Message to the customer. The first one stops the first-response clock."""
    _event(conn, ticket["ticket_id"], at, author, "REPLY", text)
    if not ticket["first_response_at"]:
        conn.execute("UPDATE tickets SET first_response_at = ? WHERE ticket_id = ?", (_ts(at), ticket["ticket_id"]))
        ticket["first_response_at"] = _ts(at)


# ------------------------------------------------------------------ SLA

def due_times(created_at: datetime, priority: str, paused_minutes: int = 0) -> tuple[datetime, datetime]:
    """SLA deadlines = creation time + the priority's hours (+ time spent waiting on the customer)."""
    response_hours, resolution_hours = config.SLA_HOURS[priority]
    return (created_at + timedelta(hours=response_hours),
            created_at + timedelta(hours=resolution_hours, minutes=paused_minutes))


def sla_clock(start: datetime, due: datetime, done: datetime | None, now: datetime) -> tuple[str, int | None]:
    """State of one SLA clock, plus minutes left (negative = overdue) while it is still running.

    MET / MISSED       the clock has stopped, on time / late
    ON TRACK / AT RISK running, with more / less than SLA_AT_RISK of the time left
    BREACHED           running and already past the deadline
    """
    if done is not None:
        return ("MET" if done <= due else "MISSED"), None
    minutes_left = int((due - now).total_seconds() // 60)
    if minutes_left < 0:
        return "BREACHED", minutes_left
    window = (due - start).total_seconds() / 60
    return ("AT RISK" if minutes_left < window * config.SLA_AT_RISK else "ON TRACK"), minutes_left


def sla_status(ticket: dict, now: datetime | None = None) -> dict:
    """Both SLA clocks for one ticket (a dict or DataFrame row)."""
    now = now or _now()
    created = _dt(ticket["created_at"])
    result = {}
    for clock, due_col, done_col in [("response", "response_due", "first_response_at"),
                                     ("resolution", "resolution_due", "resolved_at")]:
        done = _dt(ticket[done_col])
        if done is None and ticket["status"] == "Closed":        # withdrawn before it was answered
            state, left = "N/A", None
        elif clock == "resolution" and ticket["status"] == "Waiting on customer":
            # Paused: the time left is frozen at the moment we started waiting.
            state, left = sla_clock(created, _dt(ticket[due_col]), None, _dt(ticket["waiting_since"]))
            state = "BREACHED" if state == "BREACHED" else "PAUSED"
        else:
            state, left = sla_clock(created, _dt(ticket[due_col]), done, now)
        result[clock], result[f"{clock}_min_left"] = state, left
    return result


def format_minutes(minutes: int | None, suffix: bool = True) -> str:
    """240 -> '4h 00m left', -75 -> '1h 15m overdue', 3000 -> '2d 2h left'."""
    if minutes is None or pd.isna(minutes):
        return ""
    m = abs(int(minutes))
    text = f"{m // 1440}d {m % 1440 // 60}h" if m >= 1440 else f"{m // 60}h {m % 60:02d}m"
    return f"{text} {'left' if minutes >= 0 else 'overdue'}" if suffix else text


# ------------------------------------------------------------------ actions

def create_ticket(reporter: str, subject: str, description: str, priority: str = "P3",
                  customer: str = config.CUSTOMER, scenario_id: int | None = None,
                  at: datetime | None = None) -> str:
    """A customer raises a ticket. Returns the new ticket id (TCK-1001, TCK-1002, ...)."""
    at = at or _now()
    if priority not in PRIORITIES:
        raise TicketError(f"Unknown priority {priority!r}. Use one of {list(PRIORITIES)}.")
    response_due, resolution_due = due_times(at, priority)
    with connect() as conn:
        last = conn.execute("SELECT MAX(CAST(SUBSTR(ticket_id, 5) AS INTEGER)) FROM tickets").fetchone()[0]
        ticket_id = f"TCK-{(last or 1000) + 1}"
        conn.execute(
            "INSERT INTO tickets (ticket_id, created_at, customer, reporter, subject, description, priority, "
            "scenario_id, response_due, resolution_due) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ticket_id, _ts(at), customer, reporter, subject, description, priority,
             scenario_id, _ts(response_due), _ts(resolution_due)))
        _event(conn, ticket_id, at, reporter, "CREATED", f"Raised as {priority}: {subject}")
    return ticket_id


def triage(ticket_id: str, priority: str, feature: str, reason: str,
           at: datetime | None = None, author: str = "Support") -> None:
    """Set the priority and affected feature. SLA deadlines are recalculated from the creation time."""
    at = at or _now()
    if priority not in PRIORITIES:
        raise TicketError(f"Unknown priority {priority!r}. Use one of {list(PRIORITIES)}.")
    if feature not in FEATURES:
        raise TicketError(f"Unknown feature {feature!r}. Use one of {FEATURES}.")
    with connect() as conn:
        t = _load(conn, ticket_id)
        response_due, resolution_due = due_times(_dt(t["created_at"]), priority, t["paused_minutes"])
        conn.execute("UPDATE tickets SET priority = ?, feature = ?, response_due = ?, resolution_due = ? "
                     "WHERE ticket_id = ?", (priority, feature, _ts(response_due), _ts(resolution_due), ticket_id))
        change = f"{t['priority']} -> {priority}" if t["priority"] != priority else f"{priority} confirmed"
        _event(conn, ticket_id, at, author, "TRIAGE", f"Priority {change}, feature {feature}. {reason}")


def reply(ticket_id: str, text: str, at: datetime | None = None, author: str = "Support") -> None:
    """Send a message to the customer without changing the status."""
    with connect() as conn:
        _send_reply(conn, _load(conn, ticket_id), text, at or _now(), author)


def add_note(ticket_id: str, text: str, at: datetime | None = None, author: str = "Support") -> None:
    """Internal note - never shown to the customer."""
    with connect() as conn:
        _load(conn, ticket_id)
        _event(conn, ticket_id, at or _now(), author, "NOTE", text)


def change_status(ticket_id: str, new_status: str, reply_text: str | None = None,
                  resolution_note: str | None = None, root_cause_type: str | None = None,
                  at: datetime | None = None, author: str = "Support") -> None:
    """Move a ticket along the status flow, optionally sending the customer a reply at the same time.

    Rules on top of NEXT_STATUSES:
      * "Waiting on customer" needs a reply (you must tell them what you need)
      * "Resolved" needs a resolution note
    """
    at = at or _now()
    with connect() as conn:
        t = _load(conn, ticket_id)
        old = t["status"]
        if new_status not in NEXT_STATUSES[old]:
            allowed = ", ".join(NEXT_STATUSES[old]) or "nothing - Closed is final"
            raise TicketError(f"{ticket_id}: cannot go from '{old}' to '{new_status}'. Allowed: {allowed}.")
        if new_status == "Waiting on customer" and not reply_text:
            raise TicketError("Moving to 'Waiting on customer' needs a reply saying what you need from them.")
        if new_status == "Resolved" and not resolution_note:
            raise TicketError("Resolving a ticket needs a resolution note.")
        if root_cause_type and root_cause_type not in ROOT_CAUSE_TYPES:
            raise TicketError(f"Unknown root cause type {root_cause_type!r}. Use one of {ROOT_CAUSE_TYPES}.")

        updates, extra = {"status": new_status}, ""
        if old == "Waiting on customer":            # customer is back: restart the resolution clock
            waited = int((at - _dt(t["waiting_since"])).total_seconds() // 60)
            paused_total = t["paused_minutes"] + waited
            resolution_due = due_times(_dt(t["created_at"]), t["priority"], paused_total)[1]
            updates.update(waiting_since=None, paused_minutes=paused_total, resolution_due=_ts(resolution_due))
            extra = f" (SLA clock was paused {format_minutes(waited, suffix=False)})"
        if new_status == "Waiting on customer":
            updates["waiting_since"] = _ts(at)
        if new_status == "Resolved":
            updates.update(resolved_at=_ts(at), resolution_note=resolution_note, root_cause_type=root_cause_type)
        if old == "Resolved" and new_status == "Investigating":
            updates["resolved_at"] = None           # reopened: the resolution clock runs again
            extra = " (reopened)"
        if new_status == "Closed":
            updates["closed_at"] = _ts(at)

        assignments = ", ".join(f"{column} = ?" for column in updates)
        conn.execute(f"UPDATE tickets SET {assignments} WHERE ticket_id = ?", (*updates.values(), ticket_id))
        _event(conn, ticket_id, at, author, "STATUS", f"{old} -> {new_status}{extra}")
        if reply_text:
            _send_reply(conn, t, reply_text, at, author)


def customer_reply(ticket_id: str, text: str, at: datetime | None = None) -> None:
    """A message from the customer. If we were waiting on them, the ticket goes back to Investigating."""
    at = at or _now()
    with connect() as conn:
        t = _load(conn, ticket_id)
        _event(conn, ticket_id, at, t["reporter"], "CUSTOMER", text)
    if t["status"] == "Waiting on customer":
        change_status(ticket_id, "Investigating", at=at, author="System")


def withdraw_scenario_tickets(scenario_id: int, at: datetime | None = None) -> list[str]:
    """Demo housekeeping only: a failure scenario was reset by hand, so its open tickets are
    closed as withdrawn (the problem no longer exists). Not part of the real support flow."""
    at = at or _now()
    with connect() as conn:
        rows = conn.execute("SELECT ticket_id, status FROM tickets WHERE scenario_id = ? AND status != 'Closed'",
                            (scenario_id,)).fetchall()
        for ticket_id, status in rows:
            conn.execute("UPDATE tickets SET status = 'Closed', closed_at = ?, waiting_since = NULL, "
                         "resolution_note = 'Withdrawn: demo scenario was reset.' WHERE ticket_id = ?",
                         (_ts(at), ticket_id))
            _event(conn, ticket_id, at, "System", "STATUS", f"{status} -> Closed (withdrawn: demo scenario reset)")
            conn.execute("UPDATE investigations SET status = 'REJECTED', decision_note = 'Ticket withdrawn' "
                         "WHERE ticket_id = ? AND status = 'AWAITING_APPROVAL'", (ticket_id,))
    return [r[0] for r in rows]


# ------------------------------------------------------------------ read helpers

def get_ticket(ticket_id: str) -> dict:
    with connect(read_only=True) as conn:
        return _load(conn, ticket_id)


def ticket_events(ticket_id: str) -> pd.DataFrame:
    return query_df("SELECT at, author, kind, body FROM ticket_events WHERE ticket_id = ? ORDER BY event_id",
                    (ticket_id,))


def list_tickets(open_only: bool = False, now: datetime | None = None) -> pd.DataFrame:
    """The ticket queue with both SLA clocks: open tickets first, then by priority and age."""
    df = query_df("SELECT * FROM tickets")
    if open_only:
        df = df[df.status.isin(OPEN_STATUSES)]
    if df.empty:
        return df
    sla = pd.DataFrame([sla_status(row, now) for _, row in df.iterrows()], index=df.index)
    df = pd.concat([df, sla], axis=1)
    df["_order"] = df.status.map({s: i for i, s in enumerate(STATUSES)})
    return df.sort_values(["_order", "priority", "created_at"]).drop(columns="_order").reset_index(drop=True)


# ------------------------------------------------------------------ command line

def _print_queue() -> None:
    q = list_tickets()
    if q.empty:
        print("No tickets.")
        return
    q["response"] = (q.response + " " + q.response_min_left.map(format_minutes)).str.strip()
    q["resolution"] = (q.resolution + " " + q.resolution_min_left.map(format_minutes)).str.strip()
    print(q[["ticket_id", "priority", "status", "feature", "subject", "response", "resolution"]]
          .fillna("-").to_string(index=False))


def _print_ticket(ticket_id: str) -> None:
    t = get_ticket(ticket_id)
    sla = sla_status(t)
    print(f"{t['ticket_id']}  [{t['priority']}]  {t['status']}  -  {t['subject']}")
    print(f"Customer: {t['customer']}   Reporter: {t['reporter']}")
    print(f"Raised: {t['created_at']}   Feature: {t['feature'] or 'not triaged yet'}")
    print(f"SLA response:   due {t['response_due']}  {sla['response']} {format_minutes(sla['response_min_left'])}")
    print(f"SLA resolution: due {t['resolution_due']}  {sla['resolution']} {format_minutes(sla['resolution_min_left'])}")
    print(f"\n{t['description']}\n\nHistory:")
    for _, e in ticket_events(ticket_id).iterrows():
        print(f"  {e['at']}  {e['kind']:<8} {e['author']}: {e['body']}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")   # ticket text contains characters like "₹"
    pd.set_option("display.width", 220)
    pd.set_option("display.max_colwidth", 60)
    _print_ticket(sys.argv[1]) if len(sys.argv) > 1 else _print_queue()
