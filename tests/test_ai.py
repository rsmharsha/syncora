"""Key tests for the AI support layer - no OpenAI calls.

The agents themselves are not unit-tested (their answers vary); what IS tested is everything
around them that must never fail: the read-only tools, the fix validation, and what happens
after a human approves a proposal.
"""
import json

from syncora import config, fixes, scenarios, tickets
from syncora.ai import investigation, tools
from syncora.ai.roles import BugReport, FixParam, Resolution, RootCause
from syncora.db import connect, query_df


def test_sql_tool_is_read_only(fresh_db):
    sales_before = query_df("SELECT COUNT(*) AS n FROM sales").n[0]
    assert "a\n1" in tools.run_select_sql("SELECT 1 AS a")
    assert "prohibited" in tools.run_select_sql("SELECT scenario_id FROM tickets")      # answer key hidden
    assert "REFUSED" in tools.run_select_sql("DELETE FROM sales")
    assert "ERROR" in tools.run_select_sql("SELECT 1; DELETE FROM sales")
    assert "ERROR" in tools.run_select_sql("WITH x AS (SELECT 1) UPDATE parts SET pack_size = 1")
    assert query_df("SELECT COUNT(*) AS n FROM sales").n[0] == sales_before


def test_fix_validation_refuses_nonsense(fresh_db):
    scenarios.inject(1)   # the resend file is loaded on top of the daily files
    refused = [
        ("CORRECT_PART_FIELD", {"part_id": "NOPE-001", "field": "pack_size", "value": "5"}),
        ("CORRECT_PART_FIELD", {"part_id": "BKT-TTH-001", "field": "pack_size", "value": "-5"}),
        ("CORRECT_PART_FIELD", {"part_id": "BKT-TTH-001", "field": "replaced_by", "value": "X"}),
        ("LINK_SUPERSESSION", {"old_part_id": "FLT-OIL-001"}),                       # missing parameter
        ("REMOVE_DUPLICATE_SALES", {"source_file": "sales_2026-10-05.csv"}),       # the ORIGINAL daily file
    ]
    for fix_id, params in refused:
        try:
            fixes.preview(fix_id, params)
            raise AssertionError(f"{fix_id} {params} should have been refused")
        except fixes.FixError:
            pass
    assert "1,298" in fixes.preview("REMOVE_DUPLICATE_SALES", {"source_file": scenarios.RESEND_FILE})


def _pack_size_case() -> tuple[RootCause, Resolution]:
    return (RootCause(root_cause="Pack size changed 5 -> 500", root_cause_type="CUSTOMER_DATA", type_reasoning="t",
                      error_code="PLN-003", evidence=["PLN-003"], symptoms=["Huge suggested orders"],
                      confidence="HIGH"),
            Resolution(fix_id="CORRECT_PART_FIELD", params=[FixParam(name="part_id", value="BKT-TTH-001"),
                       FixParam(name="field", value="pack_size"), FixParam(name="value", value="5")],
                       fix_summary="Restore pack size", customer_reply="Fixed - Syncora Support",
                       reply_template="Hi {customer_name}, fixed.", prevention="Fix it in SAP", bug_report=None))


def _proposal_awaiting_approval(ticket_id: str, root_cause: RootCause, resolution: Resolution) -> int:
    """Store a proposal exactly as run_investigation would, without calling OpenAI."""
    tickets.change_status(ticket_id, "Investigating", reply_text="Looking into it.")
    params = {p.name: p.value for p in resolution.params}
    with connect() as conn:
        return conn.execute(
            "INSERT INTO investigations (ticket_id, started_at, status, findings, root_cause, proposal, fix_preview, "
            "steps) VALUES (?, '2026-12-02 09:00:00', 'AWAITING_APPROVAL', ?, ?, ?, ?, ?)",
            (ticket_id, json.dumps({"summary": "test", "evidence": [{"source": "test", "finding": "test"}],
                                    "affected": [], "open_questions": []}),
             root_cause.model_dump_json(), resolution.model_dump_json(),
             fixes.preview(resolution.fix_id, params),
             json.dumps([{"agent": "Investigator agent", "kind": "tool_call", "tool": "run_select_sql",
                          "content": json.dumps({"sql": "SELECT part_id, pack_size FROM parts"}), "result": "ok"}])
             )).lastrowid


def test_approved_fix_is_applied_verified_and_resolves_ticket(fresh_db):
    scenarios.inject(3)
    ticket_id = query_df("SELECT ticket_id FROM tickets WHERE scenario_id = 3").ticket_id[0]
    inv_id = _proposal_awaiting_approval(ticket_id, *_pack_size_case())

    result = investigation.approve(inv_id, "Tester")

    assert result["ok"]
    assert not scenarios.SCENARIOS[3].is_active()
    t = tickets.get_ticket(ticket_id)
    assert (t["status"], t["root_cause_type"]) == ("Resolved", "CUSTOMER_DATA")
    assert investigation.get_investigation(inv_id)["status"] == "RESOLVED"
    assert "SUPPORT (Tester)" in set(query_df("SELECT changed_by FROM master_data_changes").changed_by)


def test_platform_bug_is_escalated_with_bug_report(fresh_db):
    scenarios.inject(6)
    ticket_id = query_df("SELECT ticket_id FROM tickets WHERE scenario_id = 6").ticket_id[0]
    inv_id = _proposal_awaiting_approval(
        ticket_id,
        RootCause(root_cause="Export cannot write non-ASCII characters", root_cause_type="PLATFORM_BUG",
                  type_reasoning="Valid data, export crashed", error_code="EXP-001",
                  evidence=["EXP-001 UnicodeEncodeError"], symptoms=["ERP shows old prices"], confidence="HIGH"),
        Resolution(fix_id="ESCALATE_TO_ENGINEERING", params=[], fix_summary="Escalate",
                   customer_reply="Sorry - engineering is on it. Syncora Support",
                   reply_template="Sorry {customer_name}", prevention="Fix encoding",
                   bug_report=BugReport(title="ERP export crashes on non-ASCII text", steps_to_reproduce=["a", "b"],
                                        expected="export works", actual="UnicodeEncodeError",
                                        suggested_fix="write UTF-8", workaround="manual ERP price update")))

    investigation.approve(inv_id, "Tester")

    assert (config.BUG_REPORT_DIR / f"BUG-{ticket_id}.md").exists()
    assert (config.RUNBOOK_DIR / "platform-bug-exp-001.md").exists()
    assert tickets.get_ticket(ticket_id)["status"] == "Investigating"      # open until engineering ships a fix
    assert investigation.get_investigation(inv_id)["status"] == "ESCALATED"
    assert "Sorry" in " ".join(tickets.ticket_events(ticket_id).body)       # the reply was sent


def test_proposal_must_match_root_cause_type():
    bug = RootCause(root_cause="x", root_cause_type="PLATFORM_BUG", type_reasoning="x", error_code="NONE",
                    evidence=[], symptoms=[], confidence="LOW")
    data_fix = Resolution(fix_id="NO_FIX_NEEDED", params=[], fix_summary="x", customer_reply="x",
                          reply_template="x", prevention="x", bug_report=None)
    assert "must be escalated" in investigation._proposal_problem(data_fix, bug)


def test_approval_writes_rca_runbook_and_kb_and_updates_on_recurrence(fresh_db):
    for _ in range(2):                                   # the same problem happens twice
        scenarios.inject(3)
        ticket_id = query_df("SELECT MAX(ticket_id) AS t FROM tickets WHERE scenario_id = 3").t[0]
        docs = investigation.approve(_proposal_awaiting_approval(ticket_id, *_pack_size_case()), "Tester")["docs"]
        assert "error" not in docs

    runbook = (config.RUNBOOK_DIR / "wrong-pack-size.md").read_text(encoding="utf-8")
    for section in ["## Symptoms", "## Root cause", "## Fix", "## How to confirm - diagnostic SQL",
                    "## Customer reply template", "## Incident history"]:
        assert section in runbook
    assert "WHERE error_code = 'PLN-003'" in runbook                     # standard query for the error code
    assert runbook.count("| [RCA](") == 2                               # one runbook, two incidents
    assert len(list(config.RCA_DIR.glob("RCA-*.md"))) == 2              # one RCA report per incident

    kb = query_df("SELECT article_id FROM kb_articles WHERE source = 'rca'")
    assert len(kb) == 1                                                  # updated, not duplicated
    assert "Known issue: Wrong pack size" in tools.search_kb("PLN-003 pack size")   # the knowledge loop
