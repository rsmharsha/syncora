"""Knowledge capture: turn an APPROVED investigation into documentation.

After a human approves an AI investigation (syncora/ai/investigation.py), this writes:

  docs/rca/RCA-<date>-<ticket>.md   this incident: impact, timeline, evidence, root cause, fix, verification
  docs/runbooks/<problem>.md        the playbook for this KIND of problem (symptoms, diagnostic SQL,
                                    root cause, fix, customer reply template). Created the first time;
                                    on every recurrence refreshed with the latest approved knowledge,
                                    and the incident is added to its history table.
  kb_articles "Known issue: ..."    the runbook indexed in the knowledge base - so next time the
                                    investigator's search_kb tool finds the answer straight away
  docs/bug_reports/BUG-<ticket>.md  platform bugs only: the engineering bug report

Everything is plain templating of the stored, human-approved investigation - no extra AI call.
Only approved investigations are documented, so a rejected (wrong) analysis never becomes knowledge.

Command line (re-write the documents for an approved investigation):
    python -m syncora.knowledge 3
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from syncora import config, fixes, tickets
from syncora.db import connect, query_df
from syncora.errors import ERROR_CODES

# Which runbook an incident belongs to is decided by the APPROVED fix - not by AI wording -
# so recurrences of the same problem always land in the same file.
RUNBOOK_BY_FIX = {
    "REMOVE_DUPLICATE_SALES": ("duplicate-sales-file", "Duplicate sales file loaded"),
    "RELOAD_MISSING_SALES": ("missing-sales-file", "Daily sales file not received"),
    "LINK_SUPERSESSION": ("supersession-not-linked", "New part not linked to the part it replaces"),
    "REMOVE_FX_RATE": ("wrong-exchange-rate", "Wrong exchange rate received from SAP"),
}
INCIDENTS_MARK = "<!-- incidents -->"


def runbook_for(proposal: dict, root_cause: dict) -> tuple[str, str] | None:
    """(file name, title) of the runbook for this incident, or None (e.g. a how-to question)."""
    fix_id, params = proposal["fix_id"], {p["name"]: p["value"] for p in proposal["params"]}
    if fix_id in RUNBOOK_BY_FIX:
        return RUNBOOK_BY_FIX[fix_id]
    if fix_id == "CORRECT_PART_FIELD":
        field = params.get("field", "value")
        return f"wrong-{field.replace('_', '-')}", f"Wrong {field.replace('_', ' ')} in part master data"
    if fix_id == "ESCALATE_TO_ENGINEERING":
        code = root_cause.get("error_code", "NONE")
        if code in ERROR_CODES:
            return f"platform-bug-{code.lower()}", f"Platform bug: {ERROR_CODES[code]}"
        return "platform-bug-other", "Platform bug (no error code)"
    return None


# ------------------------------------------------------------------ small helpers

def _link(target: Path, from_dir: Path) -> str:
    """Relative markdown link between two documents (works on GitHub and locally)."""
    return Path(os.path.relpath(target, from_dir)).as_posix()


def _bullets(items) -> str:
    return "\n".join(f"- {item}" for item in items) or "- (none recorded)"


def _cell(text: str, width: int = 110) -> str:
    """Text safe to put in one markdown table cell."""
    text = " ".join(str(text).split()).replace("|", "/")
    return text if len(text) <= width else text[:width - 3] + "..."


def _pretty_sql(sql: str) -> str:
    sql = " ".join(sql.split())
    return re.sub(r"\s+(FROM|WHERE|GROUP BY|HAVING|ORDER BY|LIMIT|(?:LEFT )?JOIN)\b", r"\n\1", sql,
                  flags=re.IGNORECASE).strip().rstrip(";") + ";"


def _tool_calls(inv: dict):
    for step in inv["steps"] or []:
        if step["kind"] == "tool_call":
            try:
                args = json.loads(step["content"] or "{}")
            except json.JSONDecodeError:
                args = {}
            yield step["tool"], {k: v for k, v in args.items() if v not in (None, "")}, step.get("result") or ""


def diagnostic_sql(inv: dict, error_code: str) -> list[str]:
    """The standard query for the error code + the SELECTs the investigator ran that worked."""
    queries = []
    if error_code in ERROR_CODES:
        queries.append(f"-- recent occurrences of {error_code}\nSELECT logged_at, job_name, message, details\n"
                       f"FROM app_logs\nWHERE error_code = '{error_code}'\nORDER BY log_id DESC\nLIMIT 20;")
    for tool, args, result in _tool_calls(inv):
        if tool == "run_select_sql" and "sql" in args and not result.startswith(("SQL ERROR", "REFUSED")):
            sql = _pretty_sql(args["sql"])
            if sql not in queries:
                queries.append(sql)
    return queries[:6]


def other_checks(inv: dict) -> list[str]:
    checks = []
    for tool, args, _ in _tool_calls(inv):
        if tool != "run_select_sql":
            call = f"{tool}({', '.join(f'{k}={v}' for k, v in args.items() if k != 'limit')})"
            if call not in checks:
                checks.append(call)
    return checks


def _sent_reply(ticket_id: str, fallback: str) -> str:
    """The reply as actually sent (the approver may have edited the AI's draft)."""
    replies = tickets.ticket_events(ticket_id)
    replies = replies[replies.kind == "REPLY"]
    return replies.body.iloc[-1] if len(replies) else fallback


def _duration(ticket: dict) -> str:
    if not ticket["resolved_at"]:
        return "open (escalated to engineering)" if ticket["status"] != "Closed" else "-"
    minutes = (datetime.fromisoformat(ticket["resolved_at"]) - datetime.fromisoformat(ticket["created_at"]))
    return tickets.format_minutes(int(minutes.total_seconds() // 60), suffix=False)


# ------------------------------------------------------------------ the documents

def write_bug_report(ticket: dict, root_cause: dict, findings: dict, bug: dict, approved_by: str) -> Path:
    """Markdown bug report for engineering, built from the AI's analysis after human approval."""
    config.BUG_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.BUG_REPORT_DIR / f"BUG-{ticket['ticket_id']}.md"
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(bug["steps_to_reproduce"], 1))
    sources = "\n".join(f"- `{e['source']}`: {e['finding']}" for e in findings["evidence"])
    path.write_text(f"""# BUG-{ticket['ticket_id']}: {bug['title']}

| | |
|---|---|
| Raised from | {ticket['ticket_id']} - {ticket['subject']} |
| Customer | {ticket['customer']} |
| Severity | {ticket['priority']} |
| Feature | {ticket['feature'] or '-'} |
| Error code | {root_cause.get('error_code', '-')} |
| Written | {datetime.now():%Y-%m-%d %H:%M} (approved by {approved_by}) |

## Summary
{root_cause['root_cause']}

## Why this is a platform bug
{root_cause['type_reasoning']}

## Steps to reproduce
{steps}

## Expected
{bug['expected']}

## Actual
{bug['actual']}

## Evidence
{_bullets(root_cause['evidence'])}

### Investigation trail
{sources}

## Suggested fix
{bug['suggested_fix']}

## Workaround
{bug['workaround']}
""", encoding="utf-8")
    return path


def write_rca_report(inv: dict, ticket: dict, runbook: Path | None, bug_report: Path | None) -> Path:
    config.RCA_DIR.mkdir(parents=True, exist_ok=True)
    day = (inv["decided_at"] or inv["started_at"])[:10]
    path = config.RCA_DIR / f"RCA-{day}-{ticket['ticket_id']}.md"
    rc, proposal, findings, triage = inv["root_cause"], inv["proposal"], inv["findings"], inv["triage"] or {}
    verification = inv["verification"] or {}
    nightly = ", ".join(f"{job} {status}" for job, status in (verification.get("nightly") or {}).items()) or "-"
    sla = tickets.sla_status(ticket)
    timeline = "\n".join(f"| {e['at']} | {e['kind']} | {_cell(e['author'], 40)} | {_cell(e['body'])} |"
                         for _, e in tickets.ticket_events(ticket["ticket_id"]).iterrows())
    evidence = "\n".join(f"- {e['finding']}  \n  <sub>source: `{_cell(e['source'], 150)}`</sub>"
                         for e in findings["evidence"])
    links = [f"- Runbook: [{runbook.stem}]({_link(runbook, path.parent)})" if runbook else None,
             f"- Bug report: [{bug_report.stem}]({_link(bug_report, path.parent)})" if bug_report else None]
    outcome = ("Escalated to engineering - no data change." if inv["status"] == "ESCALATED" else
               f"Applied after approval: {inv['fix_preview']}  \nVerified: {verification.get('detail', '-')}  \n"
               f"Nightly re-run: {nightly}")
    path.write_text(f"""# RCA: {ticket['subject']} ({ticket['ticket_id']})

| | |
|---|---|
| Ticket | {ticket['ticket_id']}, priority {ticket['priority']}, feature {ticket['feature'] or 'not set'}, status {ticket['status']} |
| Customer / reporter | {ticket['customer']} / {ticket['reporter']} |
| Raised | {ticket['created_at']} |
| Time to resolve | {_duration(ticket)} |
| SLA | response {sla['response']}, resolution {sla['resolution']} |
| Root cause type | **{rc['root_cause_type']}** (confidence {rc['confidence']}) |
| Error code | {rc.get('error_code', '-')} |
| Approved by | {inv['decided_by']} at {inv['decided_at']} |
| AI investigation | #{inv['investigation_id']}, model {inv['model']}, {inv['tokens_used']} tokens |

## Summary
{rc['root_cause']}

## Customer impact
{triage.get('reason', '-')}

> {ticket['description'].replace(chr(10), chr(10) + '> ')}

## Investigation
{findings['summary']}

{evidence}

## Root cause
{rc['root_cause']}

**Why {rc['root_cause_type']}:** {rc['type_reasoning']}

## Fix
`{proposal['fix_id']}` - {proposal['fix_summary']}

{outcome}

## Prevention
{proposal['prevention']}

## Reply sent to the customer
```text
{_sent_reply(ticket['ticket_id'], proposal['customer_reply'])}
```

## Timeline
| Time | Event | By | Detail |
|---|---|---|---|
{timeline}

## Related
{chr(10).join(link for link in links if link) or '- none'}
""", encoding="utf-8")
    return path


def update_runbook(inv: dict, ticket: dict, rca_report: Path, bug_report: Path | None) -> Path | None:
    """Create the runbook for this kind of problem, or refresh it and add this incident to its history."""
    found = runbook_for(inv["proposal"], inv["root_cause"])
    if found is None:
        return None
    name, title = found
    config.RUNBOOK_DIR.mkdir(parents=True, exist_ok=True)
    path = config.RUNBOOK_DIR / f"{name}.md"
    rc, proposal = inv["root_cause"], inv["proposal"]
    code = rc.get("error_code", "NONE")
    day = (inv["decided_at"] or inv["started_at"])[:10]

    # Incident history: keep the rows already in the file, replace/add this incident's row.
    old_rows = []
    if path.exists() and INCIDENTS_MARK in (text := path.read_text(encoding="utf-8")):
        old_rows = [line for line in text.split(INCIDENTS_MARK)[1].splitlines() if line.startswith("| 20")]
    row = (f"| {day} | {ticket['ticket_id']} | {_cell(rc['root_cause'])} | {_cell(inv['decided_by'], 30)} | "
           f"[RCA]({_link(rca_report, path.parent)}) |")
    rows = [r for r in old_rows if not r.startswith(f"| {day} | {ticket['ticket_id']} |")] + [row]

    if proposal["fix_id"] == "ESCALATE_TO_ENGINEERING":
        bug = proposal.get("bug_report") or {}
        fix = (f"No data fix - this is a platform bug. Escalate to engineering (`ESCALATE_TO_ENGINEERING`) "
               f"with a bug report" + (f" - latest: [{bug_report.stem}]({_link(bug_report, path.parent)})"
                                       if bug_report else "") + ".\n\n"
               f"**Workaround for the customer:** {bug.get('workaround', '-')}\n\n"
               f"**Suggested engineering fix:** {bug.get('suggested_fix', '-')}")
    else:
        fix = (f"Fix catalogue: `{proposal['fix_id']}` - {fixes.FIXES[proposal['fix_id']].what_it_does}\n\n"
               f"Latest occurrence: {inv['fix_preview']}  \n"
               f"Verified by: {(inv['verification'] or {}).get('detail', '-')}")
    sql = "\n\n".join(diagnostic_sql(inv, code))
    checks = ", ".join(f"`{c}`" for c in other_checks(inv)) or "-"
    template = proposal.get("reply_template") or proposal["customer_reply"]
    tags = ",".join(dict.fromkeys(t for t in [name, code, proposal["fix_id"], rc["root_cause_type"],
                                              ticket["feature"] or "", "runbook"] if t and t != "NONE"))

    path.write_text(f"""# Runbook: {title}
<!-- kb-tags: {tags} -->
<!-- kb-feature: {ticket['feature'] or 'Platform'} -->

> Maintained automatically from approved RCAs - last updated {day} from {ticket['ticket_id']}.
> Root cause type: **{rc['root_cause_type']}** | Error code: **{code}** | Occurrences: {len(rows)}

## Symptoms
{_bullets(rc.get('symptoms') or [ticket['subject']])}

## Root cause
{rc['root_cause']}

## Fix
{fix}

## Prevention
{proposal['prevention']}

## How to confirm - diagnostic SQL
```sql
{sql}
```
Other checks used: {checks}

## Customer reply template
```text
{template}
```

## Incident history
{INCIDENTS_MARK}
| Date | Ticket | Root cause | Approved by | Report |
|---|---|---|---|---|
{chr(10).join(rows)}
""", encoding="utf-8")
    return path


def index_runbook(path: Path) -> str:
    """Add or update the knowledge base article for a runbook. Returns its article id."""
    text = path.read_text(encoding="utf-8")
    title = "Known issue: " + text.splitlines()[0].removeprefix("# Runbook: ").strip()
    tags = (re.search(r"<!-- kb-tags: (.*?) -->", text) or [None, ""])[1]
    feature = (re.search(r"<!-- kb-feature: (.*?) -->", text) or [None, "Platform"])[1]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with connect() as conn:
        existing = conn.execute("SELECT article_id FROM kb_articles WHERE title = ?", (title,)).fetchone()
        if existing:
            conn.execute("UPDATE kb_articles SET body = ?, tags = ?, feature = ?, updated_at = ? WHERE article_id = ?",
                         (text, tags, feature, now, existing[0]))
            return existing[0]
        last = conn.execute("SELECT MAX(CAST(SUBSTR(article_id, 4) AS INTEGER)) FROM kb_articles").fetchone()[0]
        article_id = f"KB-{(last or 0) + 1:04d}"
        conn.execute("INSERT INTO kb_articles (article_id, title, feature, tags, body, source, created_at, updated_at) "
                     "VALUES (?, ?, ?, ?, ?, 'rca', ?, ?)", (article_id, title, feature, tags, text, now, now))
        return article_id


def index_all_runbooks() -> int:
    """Called by setup_db: the runbooks in docs/ survive a database rebuild, so re-index them."""
    paths = sorted(config.RUNBOOK_DIR.glob("*.md")) if config.RUNBOOK_DIR.exists() else []
    for path in paths:
        index_runbook(path)
    return len(paths)


def document_investigation(inv: dict) -> dict:
    """Write all documents for an approved investigation. Returns {document: path or id}."""
    if inv["status"] not in ("RESOLVED", "ESCALATED"):
        raise ValueError(f"Investigation {inv['investigation_id']} is {inv['status']} - only approved ones are documented.")
    ticket = tickets.get_ticket(inv["ticket_id"])
    bug = config.BUG_REPORT_DIR / f"BUG-{ticket['ticket_id']}.md"
    bug = bug if inv["status"] == "ESCALATED" and bug.exists() else None
    name = runbook_for(inv["proposal"], inv["root_cause"])
    runbook = config.RUNBOOK_DIR / f"{name[0]}.md" if name else None
    rca = write_rca_report(inv, ticket, runbook, bug)
    docs = {"rca_report": rca}
    if runbook:
        docs["runbook"] = update_runbook(inv, ticket, rca, bug)
        docs["kb_article"] = index_runbook(docs["runbook"])
    if bug:
        docs["bug_report"] = bug
    return {k: (_link(v, config.ROOT) if isinstance(v, Path) and v.is_relative_to(config.ROOT) else str(v))
            for k, v in docs.items()}


if __name__ == "__main__":
    from syncora.ai.investigation import get_investigation
    sys.stdout.reconfigure(encoding="utf-8")
    for doc, where in document_investigation(get_investigation(int(sys.argv[1]))).items():
        print(f"{doc:<12} {where}")
