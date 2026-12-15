"""Key tests for ticket SLAs and the status flow (fixed timestamps, so results never depend on the clock)."""
from datetime import datetime, timedelta

import pytest

from syncora import tickets
from syncora.tickets import TicketError

T0 = datetime(2026, 12, 2, 9, 0)


def h(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def test_due_times():
    assert tickets.due_times(T0, "P1") == (h(1), h(8))
    assert tickets.due_times(T0, "P4", paused_minutes=90)[1] == h(121.5)   # waiting time pushes resolution out


@pytest.mark.parametrize("now_h, done_h, expected", [
    (1, None, "ON TRACK"),     # 7h of 8h left
    (7, None, "AT RISK"),      # 1h left < 25% of 8h
    (9, None, "BREACHED"),     # past the deadline, still open
    (9, 3, "MET"),             # stopped on time
    (9, 8.5, "MISSED"),        # stopped, but late
])
def test_sla_clock(now_h, done_h, expected):
    done = h(done_h) if done_h is not None else None
    state, _ = tickets.sla_clock(T0, h(8), done, h(now_h))
    assert state == expected


def test_status_flow_and_sla_pause(fresh_db):
    tid = tickets.create_ticket("Test User", "Numbers look wrong", "Something is off.", priority="P2", at=T0)

    with pytest.raises(TicketError):                       # must investigate before resolving
        tickets.change_status(tid, "Resolved", resolution_note="x", at=h(0.1))
    tickets.change_status(tid, "Investigating", reply_text="Looking into it.", at=h(0.5))
    with pytest.raises(TicketError):                       # waiting needs a question for the customer
        tickets.change_status(tid, "Waiting on customer", at=h(1))
    tickets.change_status(tid, "Waiting on customer", reply_text="Which dealer?", at=h(1))
    assert tickets.sla_status(tickets.get_ticket(tid), now=h(30))["resolution"] == "PAUSED"

    tickets.customer_reply(tid, "Delhi.", at=h(4))         # 3h waiting -> back to Investigating
    t = tickets.get_ticket(tid)
    assert t["status"] == "Investigating"
    assert t["first_response_at"] == "2026-12-02 09:30:00"
    assert t["resolution_due"] == "2026-12-03 12:00:00"    # 24h SLA + 3h paused

    with pytest.raises(TicketError):                       # resolving needs a note
        tickets.change_status(tid, "Resolved", at=h(5))
    tickets.change_status(tid, "Resolved", resolution_note="Fixed.", root_cause_type="CUSTOMER_DATA", at=h(5))
    tickets.change_status(tid, "Investigating", at=h(6))   # customer: still broken -> reopen
    assert tickets.get_ticket(tid)["resolved_at"] is None
    tickets.change_status(tid, "Resolved", resolution_note="Fixed properly.", at=h(7))
    tickets.change_status(tid, "Closed", at=h(8))
    with pytest.raises(TicketError):                       # Closed is final
        tickets.change_status(tid, "Investigating", at=h(9))

    sla = tickets.sla_status(tickets.get_ticket(tid), now=h(9))
    assert (sla["response"], sla["resolution"]) == ("MET", "MET")


def test_triage_recalculates_deadlines(fresh_db):
    tid = tickets.create_ticket("Test User", "Prices wrong", "Dealers see odd prices.", priority="P3", at=T0)
    tickets.triage(tid, "P1", "Price", "Wrong prices live for dealers.", at=h(0.2))
    t = tickets.get_ticket(tid)
    assert (t["priority"], t["feature"]) == ("P1", "Price")
    assert (t["response_due"], t["resolution_due"]) == ("2026-12-02 10:00:00", "2026-12-02 17:00:00")


def test_sample_history(fresh_db):
    q = tickets.list_tickets(now=datetime(2026, 12, 2, 9, 0)).set_index("ticket_id")
    assert list(q.status.sort_index()) == ["Closed", "Closed", "Waiting on customer"]
    assert q.loc["TCK-1002", "response"] == "MISSED"        # raised in the evening, answered next morning
    assert q.loc["TCK-1003", "resolution"] == "PAUSED"
