"""The investigator's tools - all READ-ONLY.

Five tools, the same ones a human support engineer would use:
    query_logs       search app_logs (errors, warnings, details)
    run_select_sql   any SELECT against the database
    get_job_runs     recent job history
    get_master_data  a part's master data, supersession and change history
    search_kb        keyword search in the knowledge base

Why the AI cannot change anything (defence in depth):
  1. run_select_sql opens SQLite in read-only mode (file opened with mode=ro).
  2. A SQLite *authorizer* is attached to that connection: the database engine itself
     refuses every action except reading - and refuses reads of the support tables
     (tickets, ticket_events, investigations), which hold the demo's answer key.
  3. Queries are capped at AI_SQL_MAX_ROWS rows and interrupted after AI_SQL_TIMEOUT_SEC.
The other tools only run fixed, parameterised SELECTs written by us.

Each tool is a plain Python function (easy to test) and returns plain text for the model.
"""
import sqlite3
import time

import pandas as pd

from syncora import config
from syncora.db import get_conn, query_df

HIDDEN_TABLES = {"tickets", "ticket_events", "investigations"}
MAX_OUTPUT_CHARS = 6000          # keep each tool answer small enough for the model's context

_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def _authorizer(action, arg1, arg2, db_name, trigger):
    """Called by SQLite for every step of a statement. arg1 is the table name for READ actions."""
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_DENY if arg1 in HIDDEN_TABLES else sqlite3.SQLITE_OK
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def _as_text(df: pd.DataFrame, note: str = "") -> str:
    if df.empty:
        return "No rows." + (f" {note}" if note else "")
    text = df.to_csv(index=False, lineterminator="\n")
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + "\n... (output truncated - narrow the query)"
    return text + (f"\n{note}" if note else "")


# ------------------------------------------------------------------ the tools

def query_logs(level: str | None = None, error_code: str | None = None, job_name: str | None = None,
               contains: str | None = None, limit: int = 30) -> str:
    """Search Syncora's application logs (app_logs), newest first.

    Args:
        level: INFO, WARN or ERROR. Leave empty for all levels.
        error_code: an error code such as IMP-004. Leave empty for any code.
        job_name: import_files, planning, pricing, price_export or nightly. Leave empty for all jobs.
        contains: text that must appear in the log message. Leave empty for any message.
        limit: maximum number of lines to return (1-100).
    """
    where, params = [], []
    for column, value in [("level", level), ("error_code", error_code), ("job_name", job_name)]:
        if value:
            where.append(f"{column} = ?")
            params.append(value.strip())
    if contains:
        where.append("message LIKE ?")
        params.append(f"%{contains}%")
    sql = ("SELECT log_id, logged_at, run_id, job_name, level, error_code, message, "
           "SUBSTR(details, 1, 1500) AS details FROM app_logs"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY log_id DESC LIMIT ?")
    return _as_text(query_df(sql, (*params, max(1, min(int(limit), 100)))))


def run_select_sql(sql: str) -> str:
    """Run one read-only SELECT query against the Syncora database and return the rows as CSV.

    Only SELECT (or WITH ... SELECT) is allowed; anything else is refused by the database.
    At most 50 rows are returned, so aggregate or filter instead of selecting whole tables.

    Args:
        sql: a single SQLite SELECT statement.
    """
    if not sql.strip().lower().startswith(("select", "with")):
        return "REFUSED: only SELECT queries are allowed."
    conn = get_conn(read_only=True)
    conn.set_authorizer(_authorizer)
    deadline = time.monotonic() + config.AI_SQL_TIMEOUT_SEC
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)   # non-zero = abort
    try:
        cursor = conn.execute(sql)
        columns = [c[0] for c in cursor.description]
        rows = cursor.fetchmany(config.AI_SQL_MAX_ROWS + 1)
    except sqlite3.Error as e:
        return f"SQL ERROR: {e}. (Tables {sorted(HIDDEN_TABLES)} are not available to you.)"
    finally:
        conn.close()
    note = f"(first {config.AI_SQL_MAX_ROWS} rows only)" if len(rows) > config.AI_SQL_MAX_ROWS else ""
    return _as_text(pd.DataFrame([tuple(r) for r in rows[:config.AI_SQL_MAX_ROWS]], columns=columns), note)


def get_job_runs(job_name: str | None = None, limit: int = 20) -> str:
    """Recent job runs (newest first) with status, row counts and the first error code.

    Args:
        job_name: import_files, planning, pricing, price_export or nightly. Leave empty for all jobs.
        limit: maximum number of runs to return (1-100).
    """
    sql = ("SELECT run_id, job_name, business_date, started_at, status, rows_read, rows_loaded, "
           "rows_rejected, error_code, message FROM job_runs"
           + (" WHERE job_name = ?" if job_name else "") + " ORDER BY run_id DESC LIMIT ?")
    params = ((job_name.strip(),) if job_name else ()) + (max(1, min(int(limit), 100)),)
    return _as_text(query_df(sql, params))


def get_master_data(part_id: str | None = None) -> str:
    """Part master data plus the master data change history (who changed what, when, from what to what).

    Args:
        part_id: a part number such as BKT-TTH-001. Leave empty for all parts and the latest changes.
    """
    if part_id:
        part_id = part_id.strip()
        parts = query_df("SELECT * FROM parts WHERE part_id = ?", (part_id,))
        if parts.empty:
            return f"Unknown part {part_id}. Known parts: {', '.join(query_df('SELECT part_id FROM parts').part_id)}"
        pointing = query_df("SELECT part_id FROM parts WHERE replaced_by = ?", (part_id,))
        changes = query_df("SELECT changed_at, field, old_value, new_value, changed_by FROM master_data_changes "
                           "WHERE record_id = ? ORDER BY change_id DESC LIMIT 20", (part_id,))
        superseded = ", ".join(pointing.part_id) or "none"
        return (f"PART\n{_as_text(parts)}\nParts superseded by {part_id}: {superseded}\n\n"
                f"CHANGE HISTORY\n{_as_text(changes, '(no changes recorded)' if changes.empty else '')}")
    parts = query_df("SELECT part_id, description, part_class, pack_size, lead_time_days, unit_cost, currency, "
                     "supplier_id, replaced_by FROM parts ORDER BY part_id")
    changes = query_df("SELECT changed_at, record_id, field, old_value, new_value, changed_by "
                       "FROM master_data_changes ORDER BY change_id DESC LIMIT 20")
    return f"PARTS\n{_as_text(parts)}\nLATEST CHANGES\n{_as_text(changes)}"


def search_kb(query: str) -> str:
    """Keyword search in the knowledge base (how-to articles and write-ups of past incidents).

    Args:
        query: keywords, e.g. an error code ("PLN-003") or a symptom ("pack size large order").
    """
    words = [w.lower() for w in query.replace(",", " ").split() if len(w) > 2]
    kb = query_df("SELECT article_id, title, tags, body FROM kb_articles")
    if kb.empty or not words:
        return "No matching articles."

    def score(row) -> int:
        title, tags, body = row.title.lower(), str(row.tags).lower(), row.body.lower()
        return sum(3 * title.count(w) + 2 * tags.count(w) + body.count(w) for w in words)

    kb["score"] = kb.apply(score, axis=1)
    top = kb[kb.score > 0].sort_values("score", ascending=False).head(3)
    if top.empty:
        return "No matching articles."
    return "\n\n---\n\n".join(f"{r.article_id}: {r.title}\n{r.body[:2500]}" for r in top.itertuples())


ALL_TOOLS = [query_logs, run_select_sql, get_job_runs, get_master_data, search_kb]


def describe_schema() -> str:
    """Compact list of the tables and columns the investigator may query (for its instructions)."""
    with get_conn(read_only=True) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        lines = []
        for table in tables:
            if table in HIDDEN_TABLES:
                continue
            columns = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
            lines.append(f"- {table}({', '.join(columns)})")
    return "\n".join(lines)
