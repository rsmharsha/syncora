"""The fix catalogue: the ONLY changes the support process can make - plain Python, no AI.

The Resolver agent picks a fix_id and its parameters. Then:
    preview(fix_id, params)            validate against live data and describe exactly what will change
    -- a human approves --
    apply(fix_id, params, approved_by) re-validate, change the data (with an audit trail),
                                       re-run the nightly jobs, verify with the shared health checks
For a platform bug there is no data fix: write_bug_report() writes an engineering bug report.

Keeping fixes in a small fixed catalogue (instead of letting the AI write SQL) means every
possible change is known in advance, reviewed in code and testable.
"""
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import pandas as pd

from syncora import config, health
from syncora.db import connect, query_df
from syncora.jobs import run_nightly
from syncora.masterdata import EDITABLE_PART_FIELDS, update_part


class FixError(ValueError):
    """The proposed fix does not make sense for the current data - nothing was changed."""


def _scalar(sql: str, params: tuple = ()):
    df = query_df(sql, params)
    return None if df.empty else df.iloc[0, 0]


# ================================================================== 1. duplicate sales file

def _preview_duplicates(p: dict) -> str:
    rows = _scalar("SELECT COUNT(*) FROM sales WHERE source_file = ?", (p["source_file"],))
    if not rows:
        raise FixError(f"No sales rows were loaded from '{p['source_file']}'.")
    # Only the LATER copy is the duplicate: each row must repeat a row loaded earlier from another file.
    dupes = _scalar("""SELECT COUNT(*) FROM sales s WHERE s.source_file = ? AND EXISTS (
                         SELECT 1 FROM sales o WHERE o.sale_date = s.sale_date AND o.location_id = s.location_id
                         AND o.part_id = s.part_id AND o.source_file != s.source_file AND o.sale_id < s.sale_id)""",
                    (p["source_file"],))
    if dupes < rows:
        raise FixError(f"Only {dupes} of {rows} rows from '{p['source_file']}' repeat rows loaded earlier - "
                       f"refusing to delete original data. Pick the file that was loaded later.")
    return f"Delete {rows:,} sales rows loaded from '{p['source_file']}' (each repeats a row loaded earlier)."


def _apply_duplicates(p: dict, who: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sales WHERE source_file = ?", (p["source_file"],))


def _verify_duplicates(p: dict) -> tuple[bool, str]:
    dupes = health.duplicate_sales()
    return dupes.empty, "No duplicate sales rows remain." if dupes.empty else f"{len(dupes)} duplicated rows remain."


# ================================================================== 2. missing sales file

def _preview_missing(p: dict) -> str:
    fresh = health.sales_freshness()
    if not fresh["stale"]:
        raise FixError(f"Sales data is up to date (latest {fresh['latest']}) - nothing is missing.")
    return (f"Customer re-sends {', '.join(fresh['missing_files'])} from SAP; the nightly import loads it. "
            f"(Demo: the file waiting in the simulated SAP outbox is delivered.)")


def _apply_missing(p: dict, who: str) -> None:
    from syncora.scenarios import deliver_sap_outbox   # simulation of the customer re-sending the file
    deliver_sap_outbox()


def _verify_missing(p: dict) -> tuple[bool, str]:
    fresh = health.sales_freshness()
    return (not fresh["stale"],
            f"Sales data is up to date to {fresh['latest']}." if not fresh["stale"]
            else f"Still stale: latest {fresh['latest']}, missing {', '.join(fresh['missing_files'])}.")


# ================================================================== 3. wrong master data value

PART_FIELDS = sorted(EDITABLE_PART_FIELDS - {"replaced_by"})   # supersession has its own fix


def _parse_part_value(field: str, value: str):
    """Turn the text value into the right type and refuse nonsense before it reaches the database."""
    value = value.strip()
    if field in ("pack_size", "lead_time_days"):
        if not value.isdigit() or int(value) <= 0:
            raise FixError(f"{field} must be a positive whole number, got '{value}'.")
        return int(value)
    if field == "unit_cost":
        try:
            number = float(value)
        except ValueError:
            raise FixError(f"unit_cost must be a number, got '{value}'.") from None
        if number <= 0:
            raise FixError("unit_cost must be positive.")
        return number
    if field == "currency" and value not in ("INR", "GBP", "EUR"):
        raise FixError("currency must be INR, GBP or EUR.")
    if field == "part_class" and not _scalar("SELECT 1 FROM price_rules WHERE part_class = ?", (value,)):
        raise FixError(f"Unknown part_class '{value}'.")
    if field == "supplier_id" and not _scalar("SELECT 1 FROM suppliers WHERE supplier_id = ?", (value,)):
        raise FixError(f"Unknown supplier '{value}'.")
    if not value:
        raise FixError(f"{field} cannot be empty.")
    return value


def _preview_part_field(p: dict) -> str:
    if p["field"] not in PART_FIELDS:
        raise FixError(f"Field '{p['field']}' cannot be corrected with this fix. Allowed: {', '.join(PART_FIELDS)}.")
    old = query_df(f"SELECT {p['field']} AS v FROM parts WHERE part_id = ?", (p["part_id"],))
    if old.empty:
        raise FixError(f"Unknown part '{p['part_id']}'.")
    new, current = _parse_part_value(p["field"], p["value"]), old.v[0]
    current = current.item() if hasattr(current, "item") else current     # numpy number -> plain Python
    if str(current) == str(new):
        raise FixError(f"{p['part_id']} {p['field']} is already {new}.")
    return (f"Change {p['part_id']} {p['field']} from {current!r} to {new!r} "
            f"(recorded in the master data change history).")


def _apply_part_field(p: dict, who: str) -> None:
    update_part(p["part_id"], p["field"], _parse_part_value(p["field"], p["value"]), changed_by=who)


def _verify_part_field(p: dict) -> tuple[bool, str]:
    big = health.oversized_orders()
    big = big[big.part_id == p["part_id"]]
    price = _scalar("SELECT status FROM price_list WHERE part_id = ?", (p["part_id"],))
    ok = big.empty and price in ("OK", None)
    return ok, (f"{p['part_id']}: order sizes plausible, price status {price}." if ok
                else f"{p['part_id']}: {len(big)} oversized order(s), price status {price}.")


# ================================================================== 4. supersession link missing

def _preview_supersession(p: dict) -> str:
    old, new = p["old_part_id"], p["new_part_id"]
    parts = query_df("SELECT part_id, replaced_by FROM parts").set_index("part_id").replaced_by
    for part in (old, new):
        if part not in parts.index:
            raise FixError(f"Unknown part '{part}'.")
    if old == new:
        raise FixError("A part cannot replace itself.")
    if parts[old] == new:
        raise FixError(f"{old} is already replaced by {new}.")
    if pd.notna(parts[new]):
        raise FixError(f"{new} is itself superseded by {parts[new]} - link to the current part instead.")
    current = "nothing" if pd.isna(parts[old]) else parts[old]
    return (f"Set {old} 'replaced by' from {current} to {new}: {old}'s sales history and stock "
            f"will count for {new}, and {old} will no longer be ordered.")


def _apply_supersession(p: dict, who: str) -> None:
    update_part(p["old_part_id"], "replaced_by", p["new_part_id"], changed_by=who)


def _verify_supersession(p: dict) -> tuple[bool, str]:
    zero = health.zero_forecast_parts()
    ok = p["new_part_id"] not in zero
    forecast = _scalar("SELECT ROUND(SUM(monthly_forecast), 1) FROM recommendations "
                       "WHERE part_id = ? AND location_type = 'DEALER'", (p["new_part_id"],))
    return ok, f"{p['new_part_id']} dealer forecast is now {forecast}/month." if ok else \
        f"{p['new_part_id']} still has zero forecast at every dealer."


# ================================================================== 5. wrong exchange rate

def _preview_fx(p: dict) -> str:
    currency, rate_date = p["currency"].upper(), p["rate_date"]
    try:
        date.fromisoformat(rate_date)
    except ValueError:
        raise FixError(f"rate_date must be YYYY-MM-DD, got '{rate_date}'.") from None
    rate = query_df("SELECT inr_per_unit, source_file FROM exchange_rates WHERE currency = ? AND rate_date = ?",
                    (currency, rate_date))
    if rate.empty:
        raise FixError(f"No {currency} rate dated {rate_date}.")
    prev = query_df("SELECT rate_date, inr_per_unit FROM exchange_rates WHERE currency = ? AND rate_date < ? "
                    "ORDER BY rate_date DESC LIMIT 1", (currency, rate_date))
    if prev.empty:
        raise FixError(f"No earlier {currency} rate to fall back to - ask the customer for a corrected rate instead.")
    return (f"Delete the {currency} rate {rate.inr_per_unit[0]} dated {rate_date} (from {rate.source_file[0]}). "
            f"Prices fall back to {prev.inr_per_unit[0]} dated {prev.rate_date[0]} until the customer sends "
            f"a corrected rate; the ERP price file is re-exported.")


def _apply_fx(p: dict, who: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM exchange_rates WHERE currency = ? AND rate_date = ?",
                     (p["currency"].upper(), p["rate_date"]))


def _verify_fx(p: dict) -> tuple[bool, str]:
    jumps = health.fx_jumps()
    jumps = jumps[jumps.currency == p["currency"].upper()] if not jumps.empty else jumps
    erp = health.erp_out_of_sync()
    ok = jumps.empty and erp == 0
    return ok, f"{p['currency'].upper()} rate plausible again; ERP prices in sync." if ok else \
        f"Rate jumps remaining: {len(jumps)}, ERP parts out of sync: {erp}."


# ================================================================== no data change

def _preview_escalate(p: dict) -> str:
    return "No data change. An engineering bug report is written and the customer gets the reply."


def _preview_no_fix(p: dict) -> str:
    return "No data change. Only the reply is sent to the customer."


# ================================================================== the catalogue

@dataclass(frozen=True)
class Fix:
    params: tuple[str, ...]
    what_it_does: str                                     # shown to the Resolver agent and the approver
    preview: Callable[[dict], str]
    apply: Callable[[dict, str], None] | None = None      # None = no data change
    verify: Callable[[dict], tuple[bool, str]] | None = None


FIXES = {
    "REMOVE_DUPLICATE_SALES": Fix(
        ("source_file",), "Delete the sales rows loaded from one file that repeats data already loaded "
        "(source_file = that file's name), then re-run the nightly jobs.",
        _preview_duplicates, _apply_duplicates, _verify_duplicates),
    "RELOAD_MISSING_SALES": Fix(
        (), "The customer re-sends the daily sales file(s) that never arrived; the nightly import loads them.",
        _preview_missing, _apply_missing, _verify_missing),
    "CORRECT_PART_FIELD": Fix(
        ("part_id", "field", "value"), f"Correct one master data field of a part ({', '.join(PART_FIELDS)}) "
        "with an audit trail, then re-run the nightly jobs. The customer must also correct it in SAP.",
        _preview_part_field, _apply_part_field, _verify_part_field),
    "LINK_SUPERSESSION": Fix(
        ("old_part_id", "new_part_id"), "Record that old_part_id is replaced by new_part_id, so the old part's "
        "sales history and stock count for the new part; then re-run the nightly jobs.",
        _preview_supersession, _apply_supersession, _verify_supersession),
    "REMOVE_FX_RATE": Fix(
        ("currency", "rate_date"), "Delete one wrong exchange rate (rate_date as YYYY-MM-DD) so pricing falls "
        "back to the previous valid rate; re-run pricing and the ERP export. The customer must send a corrected rate.",
        _preview_fx, _apply_fx, _verify_fx),
    "ESCALATE_TO_ENGINEERING": Fix(
        (), "Platform bug: no data change. An engineering bug report is written.", _preview_escalate),
    "NO_FIX_NEEDED": Fix(
        (), "Nothing is broken (a question or expected behaviour): only reply to the customer.", _preview_no_fix),
}


def catalogue_text() -> str:
    """The catalogue as text for the Resolver agent's instructions."""
    return "\n".join(f"- {fix_id} - params: {', '.join(f.params) or 'none'} - {f.what_it_does}"
                     for fix_id, f in FIXES.items())


def _checked_params(fix_id: str, params: dict) -> dict:
    if fix_id not in FIXES:
        raise FixError(f"Unknown fix '{fix_id}'.")
    expected, given = set(FIXES[fix_id].params), set(params)
    if expected != given:
        raise FixError(f"{fix_id} needs parameters {sorted(expected) or 'none'}, got {sorted(given) or 'none'}.")
    return {k: str(v).strip() for k, v in params.items()}


def preview(fix_id: str, params: dict) -> str:
    """Validate a proposed fix against the live data and say exactly what it would change."""
    return FIXES[fix_id].preview(_checked_params(fix_id, params))


def apply(fix_id: str, params: dict, approved_by: str) -> dict:
    """Apply an APPROVED fix: re-validate, change the data, re-run the nightly jobs, verify."""
    fix, p = FIXES[fix_id], _checked_params(fix_id, params)
    if fix.apply is None:
        raise FixError(f"{fix_id} makes no data change - nothing to apply.")
    change = fix.preview(p)                      # data may have changed since the proposal was made
    fix.apply(p, f"SUPPORT ({approved_by})")
    nightly = run_nightly()
    ok, detail = fix.verify(p)
    return {"ok": ok, "change": change, "detail": detail, "nightly": nightly,
            "health": health.run_all().to_dict("records")}


# ================================================================== platform bug -> engineering

def write_bug_report(ticket: dict, root_cause: dict, findings: dict, bug: dict, approved_by: str) -> Path:
    """Markdown bug report for engineering, built from the AI's analysis after human approval."""
    config.BUG_REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.BUG_REPORT_DIR / f"BUG-{ticket['ticket_id']}.md"
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(bug["steps_to_reproduce"], 1))
    evidence = "\n".join(f"- {e}" for e in root_cause["evidence"])
    sources = "\n".join(f"- `{e['source']}`: {e['finding']}" for e in findings["evidence"])
    path.write_text(f"""# BUG-{ticket['ticket_id']}: {bug['title']}

| | |
|---|---|
| Raised from | {ticket['ticket_id']} - {ticket['subject']} |
| Customer | {ticket['customer']} |
| Severity | {ticket['priority']} |
| Feature | {ticket['feature'] or '-'} |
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
{evidence}

### Investigation trail
{sources}

## Suggested fix
{bug['suggested_fix']}

## Workaround
{bug['workaround']}
""", encoding="utf-8")
    return path
