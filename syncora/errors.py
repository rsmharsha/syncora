"""Error codes used in job_runs and app_logs.

Every problem the platform detects gets a short, searchable code. Support engineers
(and the AI investigator) can search the logs for a code and look up what it means here.

Prefixes: IMP = import, PLN = planning, PRC = pricing, EXP = ERP export, JOB = unexpected crash.
"""

ERROR_CODES = {
    # Import of inbound files from the customer's SAP
    "IMP-001": "Inbound file has missing or wrong columns - the whole file was rejected",
    "IMP-002": "Expected daily sales file not received - sales data is stale",
    "IMP-003": "Rows rejected by validation (unknown part/dealer, bad date, non-positive quantity or rate)",
    "IMP-004": "File contains rows that duplicate sales already loaded from another file (loaded anyway)",
    "IMP-005": "Unknown file type in the inbound folder - file skipped",
    # Planning
    "PLN-001": "Forecast is based on stale sales data",
    "PLN-002": "Active part has zero forecast at every dealer (new part without history? check supersession)",
    "PLN-003": "Suggested order is unusually large compared with the forecast (check pack size)",
    "PLN-004": "Total dealer forecast changed sharply versus the previous run",
    # Pricing
    "PRC-001": "Exchange rate missing for the supplier currency - part could not be priced",
    "PRC-002": "Exchange rate changed sharply versus the previous rate - please verify",
    # ERP export
    "EXP-001": "ERP price export failed - the ERP keeps the previous price file",
    # Anything we did not anticipate
    "JOB-001": "Unexpected job failure - see the traceback in the log details",
}


def describe(code: str) -> str:
    """Human-readable meaning of an error code."""
    return ERROR_CODES.get(code, "Unknown error code")
