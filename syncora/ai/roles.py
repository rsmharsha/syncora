"""The four AI agents: who they are, what they may use, and what they must return.

    Triage        ticket text                -> priority + feature             (no tools)
    Investigator  ticket + triage            -> evidence                       (5 read-only tools)
    RCA           ticket + evidence          -> root cause, CUSTOMER_DATA or PLATFORM_BUG  (no tools)
    Resolver      ticket + RCA + evidence    -> one fix from a fixed catalogue + customer reply  (no tools)

Every agent returns a typed object (Pydantic model), not free text, so the code can
check and store each answer. The agents never change data: the Resolver only
*proposes* a fix by id; a human approves it and plain Python applies it (syncora/fixes.py).
"""
import os
from typing import Literal

from agents import Agent, function_tool
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from syncora import config, fixes, tickets
from syncora.ai import tools
from syncora.errors import ERROR_CODES

load_dotenv(config.ROOT / ".env")


# ------------------------------------------------------------------ what each agent returns

class TriageResult(BaseModel):
    priority: Literal["P1", "P2", "P3", "P4"]
    feature: Literal["Inventory", "Retail", "Price", "Platform"]
    reason: str = Field(description="One sentence: business impact and scope that justify the priority.")


class Evidence(BaseModel):
    source: str = Field(description="Tool and arguments or SQL that produced it, e.g. query_logs(error_code=PLN-003)")
    finding: str = Field(description="What it showed, with the concrete values, ids and timestamps.")


class InvestigationReport(BaseModel):
    summary: str = Field(description="What is wrong, in 2-4 sentences.")
    evidence: list[Evidence]
    affected: list[str] = Field(description="Affected parts, locations, files or currencies.")
    open_questions: list[str] = Field(description="Anything still unexplained (empty if none).")


class RootCause(BaseModel):
    root_cause: str = Field(description="The single underlying cause, in plain English.")
    root_cause_type: Literal["CUSTOMER_DATA", "PLATFORM_BUG"]
    type_reasoning: str = Field(description="Why this type and not the other one.")
    error_code: str = Field(description="The error code in the logs closest to the root cause, not a downstream "
                                        "symptom (e.g. PLN-003), or NONE.")
    evidence: list[str] = Field(description="The key facts that prove the root cause.")
    symptoms: list[str] = Field(description="How this KIND of problem shows up for users and in the logs, written "
                                            "generically for a runbook (no customer or person names).")
    confidence: Literal["HIGH", "MEDIUM", "LOW"]


class FixParam(BaseModel):
    name: str
    value: str


class BugReport(BaseModel):
    title: str
    steps_to_reproduce: list[str]
    expected: str
    actual: str
    suggested_fix: str = Field(description="Where in the platform the problem is and how engineering could fix it.")
    workaround: str


class Resolution(BaseModel):
    fix_id: Literal[tuple(fixes.FIXES)]                          # only fixes from the catalogue
    params: list[FixParam] = Field(description="Exactly the parameters the chosen fix needs.")
    fix_summary: str = Field(description="One or two sentences for the engineer who approves the fix.")
    customer_reply: str = Field(description="The reply to the customer, ready to send.")
    reply_template: str = Field(description="The same reply as a reusable template for this kind of problem: "
                                            "placeholders like {customer_name}, {part_id}, {old_value}, {new_value} "
                                            "instead of the specific names and values.")
    prevention: str = Field(description="How to stop this happening again.")
    bug_report: BugReport | None = Field(description="Only for ESCALATE_TO_ENGINEERING, otherwise null.")


# ------------------------------------------------------------------ instructions

PRODUCT = f"""Syncora is an aftermarket spare-parts planning SaaS used by {config.CUSTOMER}, a construction
equipment maker in India, and its dealers. Network: suppliers -> central warehouse CWH-PUNE -> regional
warehouses RWH-NORTH (Delhi) / RWH-SOUTH (Chennai) -> dealers DLR-DELHI, DLR-JAIPUR (North),
DLR-CHENNAI, DLR-BLR (South). Features:
- Inventory: 3-month moving-average forecast x seasonality, safety stock and suggested orders,
  multi-echelon (dealer -> regional -> central). Fed by daily sales files from the customer's SAP.
- Retail: the dealer view of the same numbers (reorders, stock-out risk, dead stock, nearby stock).
- Price: supplier cost converted to INR with exchange rates from SAP, margin rules, competitor cap,
  and a nightly ERP price export file (erp_price_export.csv) that the customer's ERP loads.
A nightly job runs import_files -> planning -> pricing -> price_export and logs to job_runs/app_logs.
Business date: {config.BUSINESS_DATE} (the nightly run processes sales up to the day before)."""

TRIAGE_INSTRUCTIONS = f"""You are the triage agent on Syncora's support desk.
{PRODUCT}

Read the ticket and decide its priority and the affected feature.
Priority definitions:
""" + "\n".join(f"- {p}: {text}" for p, text in tickets.PRIORITIES.items()) + """

Judge by business impact: is wrong data already live for dealers or the ERP, how many parts and
locations are affected, is money at risk, is there a workaround? The customer's own priority is a
hint, not the answer. Feature: Inventory (forecasts, suggested orders, sales import), Retail (dealer
view), Price (prices, exchange rates, ERP export), Platform (anything else)."""


def investigator_instructions() -> str:
    codes = "\n".join(f"- {code}: {meaning}" for code, meaning in ERROR_CODES.items())
    return f"""You are the investigator on Syncora's support desk.
{PRODUCT}

Find out WHAT is wrong and WHY, using only your read-only tools. Never guess: every statement in
your report must come from a tool result, with the concrete values (ids, numbers, dates, file names).

Work like an experienced support engineer:
1. get_job_runs - did last night's jobs succeed? Note WARNING / FAILED runs and their error codes.
2. query_logs - read the WARN and ERROR lines; the details field often holds the exact evidence.
3. search_kb - look up the error code or symptom: articles explain codes and past incidents.
4. get_master_data - for any part involved, including WHO changed WHAT and WHEN.
5. run_select_sql - confirm with data, e.g. sales per source_file, exchange_rates history,
   recommendations and price_list rows. Aggregate; you only get {config.AI_SQL_MAX_ROWS} rows.
Use at most about 12 tool calls. Stop as soon as the evidence clearly explains the symptom.

Error codes:
{codes}

Tables you can query (SQLite):
{tools.describe_schema()}"""


RCA_INSTRUCTIONS = f"""You are the root cause analysis (RCA) agent on Syncora's support desk.
{PRODUCT}

You get a ticket and the investigator's evidence. State the single root cause in plain English and
classify it:
- CUSTOMER_DATA: the data the customer's systems sent or maintain is wrong or missing (a duplicate or
  missing file, a wrong master data value, a missing supersession link, a wrong exchange rate).
  Syncora processed it exactly as designed.
- PLATFORM_BUG: the customer's data is valid, but Syncora crashed or calculated something wrongly.
Explain why it is this type and not the other. Use only the evidence given. Confidence HIGH only
when the evidence shows the cause directly."""

RESOLVER_INSTRUCTIONS = f"""You are the resolver on Syncora's support desk.
{PRODUCT}

You get the ticket, the root cause and the evidence. Propose exactly ONE fix from this catalogue and
write the reply to the customer. You never change anything yourself: an engineer reviews your
proposal, and only after their approval does the platform apply it, re-run the jobs and verify.

Fix catalogue (fix_id - parameters - what it does):
{fixes.catalogue_text()}

Rules:
- Use the exact ids and values from the evidence (part numbers, file names, dates, currencies).
- If the root cause is PLATFORM_BUG, choose ESCALATE_TO_ENGINEERING and fill bug_report.
  Otherwise bug_report must be null.
- Customer reply: friendly and clear, no internal jargon (no table or column names, no error codes).
  Say what happened, what was done (written as if the fix has been applied and verified - it is
  only sent after that), and what they should do to stop it happening again (e.g. correct the value
  in SAP, which is their system of record). For a platform bug, apologise, say engineering is
  fixing it and give the workaround. Sign off as "Syncora Support"."""


# ------------------------------------------------------------------ the agents

def model_name() -> str | None:
    """OPENAI_MODEL from .env, or None to use the Agents SDK default."""
    return os.getenv("OPENAI_MODEL") or None


def check_api_key() -> None:
    key = os.getenv("OPENAI_API_KEY", "")
    if not key or key.startswith("sk-your"):
        raise RuntimeError("OPENAI_API_KEY is not set. Copy .env.example to .env and add your key.")


def build_agents() -> dict[str, Agent]:
    """Create the four agents (built on demand: the investigator's instructions read the live schema)."""
    model = model_name()
    return {
        "triage": Agent(name="Triage agent", instructions=TRIAGE_INSTRUCTIONS,
                        output_type=TriageResult, model=model),
        "investigator": Agent(name="Investigator agent", instructions=investigator_instructions(),
                              tools=[function_tool(f) for f in tools.ALL_TOOLS],
                              output_type=InvestigationReport, model=model),
        "rca": Agent(name="RCA agent", instructions=RCA_INSTRUCTIONS, output_type=RootCause, model=model),
        "resolver": Agent(name="Resolver agent", instructions=RESOLVER_INSTRUCTIONS,
                          output_type=Resolution, model=model),
    }
