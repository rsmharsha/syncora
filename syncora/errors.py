"""Error codes used in job_runs and app_logs.

Every problem the platform detects gets a short, searchable code. Support engineers
(and the AI investigator) can grep logs for a code and look up what it means here.

Prefixes: IMP = import, PLN = planning, PRC = pricing, EXP = ERP export, JOB = unexpected crash.
"""

ERROR_CODES = {
    # Pricing
    "PRC-001": "Exchange rate missing for the supplier currency - part could not be priced",
    # ERP export
    "EXP-001": "ERP price export failed - the ERP keeps the previous price file",
}


def describe(code: str) -> str:
    """Human-readable meaning of an error code."""
    return ERROR_CODES.get(code, "Unknown error code")
