"""Job run tracking and application logging.

Every job is wrapped in a JobRun:

    job = JobRun("planning", business_date)     # inserts a job_runs row, status RUNNING
    job.info("Planned 56 rows")                  # app_logs line, level INFO
    job.warn("PLN-001", "Sales data is stale", latest="2026-11-29")   # WARN + code + JSON details
    job.error("EXP-001", "Export failed", exception="...")             # ERROR + code + JSON details
    job.finish()                                  # FAILED if any error, WARNING if any warning, else SUCCESS

So for any problem a support engineer can answer: which job, which run, when,
what error code, and the exact details - straight from SQL.
"""
import json
from datetime import datetime

import pandas as pd

from syncora.db import connect, query_df


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class JobRun:
    def __init__(self, job_name: str, business_date):
        self.job_name = job_name
        self.business_date = str(business_date)
        self.rows_read = self.rows_loaded = self.rows_rejected = 0
        self.warnings = self.errors = 0
        self.first_warn_code = self.first_error_code = None
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO job_runs (job_name, business_date, started_at, status) VALUES (?, ?, ?, 'RUNNING')",
                (job_name, self.business_date, _now()),
            )
            self.run_id = cur.lastrowid
        self.info(f"{job_name} started (business date {self.business_date})")

    # ------------------------------------------------------------ logging
    def _log(self, level: str, code: str | None, message: str, details: dict) -> None:
        with connect() as conn:
            conn.execute(
                "INSERT INTO app_logs (logged_at, run_id, job_name, level, error_code, message, details) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_now(), self.run_id, self.job_name, level, code, message,
                 json.dumps(details, default=str) if details else None),
            )

    def info(self, message: str, **details) -> None:
        self._log("INFO", None, message, details)

    def warn(self, code: str, message: str, **details) -> None:
        self.warnings += 1
        self.first_warn_code = self.first_warn_code or code
        self._log("WARN", code, message, details)

    def error(self, code: str, message: str, **details) -> None:
        self.errors += 1
        self.first_error_code = self.first_error_code or code
        self._log("ERROR", code, message, details)

    # ------------------------------------------------------------ outcome
    @property
    def error_code(self) -> str | None:
        """The most important code of this run: first ERROR code, otherwise first WARN code."""
        return self.first_error_code or self.first_warn_code

    def finish(self, status: str | None = None, message: str | None = None) -> str:
        status = status or ("FAILED" if self.errors else "WARNING" if self.warnings else "SUCCESS")
        message = message or f"{status}: {self.errors} error(s), {self.warnings} warning(s)"
        # Plain INFO line: the problems were already logged individually, and the
        # outcome lives in job_runs - so error counts per code are never doubled.
        self.info(f"{self.job_name} finished - {message}")
        with connect() as conn:
            conn.execute(
                "UPDATE job_runs SET finished_at = ?, status = ?, rows_read = ?, rows_loaded = ?, "
                "rows_rejected = ?, error_code = ?, message = ? WHERE run_id = ?",
                (_now(), status, self.rows_read, self.rows_loaded, self.rows_rejected,
                 self.error_code, message, self.run_id),
            )
        return status


# ---------------------------------------------------------------- read helpers for the UI / agents

def recent_runs(limit: int = 20) -> pd.DataFrame:
    return query_df("SELECT * FROM job_runs ORDER BY run_id DESC LIMIT ?", (limit,))


def recent_problems(limit: int = 50) -> pd.DataFrame:
    return query_df(
        "SELECT log_id, logged_at, run_id, job_name, level, error_code, message, details "
        "FROM app_logs WHERE level IN ('WARN', 'ERROR') ORDER BY log_id DESC LIMIT ?",
        (limit,),
    )
