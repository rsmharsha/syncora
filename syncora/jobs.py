"""Nightly batch jobs.

    run_nightly()  =  import_files  ->  planning  ->  pricing  ->  price_export

Each step is its own job: one row in job_runs and detailed lines in app_logs
(see syncora/logs.py and the error codes in syncora/errors.py).

A failing step does NOT stop the next one: e.g. if the sales file is missing,
planning still runs on yesterday's data and logs a stale-data warning. Many real
batch schedules behave like this, which is exactly why support engineers must
read the logs and not just the final status.

Run by hand:  python -m syncora.jobs
"""
import shutil
import traceback
from datetime import date, datetime, timedelta

import pandas as pd

from syncora import config
from syncora.db import connect, query_df
from syncora.inventory import run_planning
from syncora.logs import JobRun
from syncora.pricing import erp_export_status, export_erp_prices, run_pricing

SALES_COLUMNS = ["sale_date", "location_id", "part_id", "qty"]
FX_COLUMNS = ["rate_date", "currency", "inr_per_unit"]
FX_CURRENCIES = {"GBP", "EUR"}
FX_JUMP_LIMIT = 0.10        # warn if a rate moves more than 10% from the previous rate
BIG_ORDER_FACTOR = 3        # warn if a dealer order is more than 3x its monthly forecast
FORECAST_JUMP_LIMIT = 0.50  # warn if total dealer forecast moves more than 50% between runs


# =================================================================== validation (pure functions)

def _parse_date(value: str) -> date | None:
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _to_number(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def validate_sales_row(row: dict, parts: set, dealers: set, business_date: date) -> str | None:
    """Return the reason a sales row is invalid, or None if it is fine."""
    sale_date = _parse_date(row["sale_date"])
    if sale_date is None:
        return f"invalid sale_date '{row['sale_date']}'"
    if sale_date >= business_date:
        return f"sale_date {sale_date} is in the future"
    if row["location_id"] not in dealers:
        return f"unknown dealer '{row['location_id']}'"
    if row["part_id"] not in parts:
        return f"unknown part '{row['part_id']}'"
    qty = _to_number(row["qty"])
    if qty is None or qty <= 0 or qty != int(qty):
        return f"qty must be a positive whole number, got '{row['qty']}'"
    return None


def validate_fx_row(row: dict, business_date: date) -> str | None:
    """Return the reason an exchange-rate row is invalid, or None if it is fine."""
    rate_date = _parse_date(row["rate_date"])
    if rate_date is None:
        return f"invalid rate_date '{row['rate_date']}'"
    if rate_date > business_date:
        return f"rate_date {rate_date} is in the future"
    if row["currency"] not in FX_CURRENCIES:
        return f"unsupported currency '{row['currency']}'"
    rate = _to_number(row["inr_per_unit"])
    if rate is None or rate <= 0:
        return f"inr_per_unit must be a positive number, got '{row['inr_per_unit']}'"
    return None


# =================================================================== job 1: import_files

def _read_inbound_csv(job: JobRun, path, required: list[str]) -> pd.DataFrame | None:
    """Read a CSV as text (so validation sees the raw values). None if columns are wrong."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    job.rows_read += len(df)
    missing = sorted(set(required) - set(df.columns))
    if missing:
        job.error("IMP-001", f"{path.name}: missing column(s) {missing} - whole file rejected",
                  file=path.name, columns_found=list(df.columns))
        job.rows_rejected += len(df)
        return None
    return df


def _split_valid(job: JobRun, path, df: pd.DataFrame, reasons: list) -> pd.DataFrame:
    """Log rejected rows (IMP-003) and return only the valid ones."""
    df = df.assign(reason=reasons)
    bad = df[df.reason.notna()]
    if len(bad):
        job.rows_rejected += len(bad)
        job.warn("IMP-003", f"{path.name}: {len(bad)} row(s) rejected by validation",
                 file=path.name, examples=bad.head(10).to_dict("records"))
    return df[df.reason.isna()].drop(columns="reason")


def _load_sales_file(job: JobRun, path, business_date: date) -> None:
    df = _read_inbound_csv(job, path, SALES_COLUMNS)
    if df is None:
        return
    parts = set(query_df("SELECT part_id FROM parts").part_id)
    dealers = set(query_df("SELECT location_id FROM locations WHERE location_type = 'DEALER'").location_id)
    reasons = [validate_sales_row(r, parts, dealers, business_date) for r in df.to_dict("records")]
    good = _split_valid(job, path, df, reasons)[SALES_COLUMNS]
    if good.empty:
        return

    # Duplicate check: are these (date, dealer, part) combinations already in the sales table?
    existing = query_df(
        "SELECT DISTINCT sale_date, location_id, part_id, source_file FROM sales WHERE sale_date BETWEEN ? AND ?",
        (good.sale_date.min(), good.sale_date.max()),
    )
    dupes = good.merge(existing, on=["sale_date", "location_id", "part_id"])
    if len(dupes):
        keys = dupes.drop_duplicates(subset=["sale_date", "location_id", "part_id"])
        other_files = sorted(dupes.source_file.unique())
        job.warn("IMP-004",
                 f"{path.name}: {len(keys)} of {len(good)} rows duplicate sales already loaded "
                 f"from {len(other_files)} other file(s) - loaded anyway",
                 file=path.name, duplicate_rows=len(keys), date_range=[good.sale_date.min(), good.sale_date.max()],
                 already_loaded_from=other_files[:5] + (["..."] if len(other_files) > 5 else []))

    good = good.assign(qty=good.qty.astype(float).astype(int), source_file=path.name,
                       loaded_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    with connect() as conn:
        good.to_sql("sales", conn, if_exists="append", index=False)
    job.rows_loaded += len(good)
    job.info(f"{path.name}: loaded {len(good)} sales rows", file=path.name, rows=len(good))


def _load_fx_file(job: JobRun, path, business_date: date) -> None:
    df = _read_inbound_csv(job, path, FX_COLUMNS)
    if df is None:
        return
    reasons = [validate_fx_row(r, business_date) for r in df.to_dict("records")]
    good = _split_valid(job, path, df, reasons)
    with connect() as conn:   # a newer file for the same date + currency replaces the old rate
        conn.executemany(
            "INSERT OR REPLACE INTO exchange_rates (rate_date, currency, inr_per_unit, source_file) VALUES (?, ?, ?, ?)",
            [(r.rate_date, r.currency, float(r.inr_per_unit), path.name) for r in good.itertuples()],
        )
    job.rows_loaded += len(good)
    job.info(f"{path.name}: loaded {len(good)} exchange rates",
             file=path.name, rates={r.currency: float(r.inr_per_unit) for r in good.itertuples()})


def _archive(path) -> None:
    """Move a processed file to inbound/archive, prefixed with a timestamp so names never clash."""
    config.ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.move(str(path), str(config.ARCHIVE_DIR / f"{stamp}_{path.name}"))


def import_files(job: JobRun, business_date: date) -> None:
    """Load every CSV waiting in data/inbound, then check that yesterday's sales arrived."""
    files = sorted(config.INBOUND_DIR.glob("*.csv"))
    if not files:
        job.info("No inbound files found")
    for path in files:
        if path.name.startswith("sales_"):
            _load_sales_file(job, path, business_date)
        elif path.name.startswith("fx_rates_"):
            _load_fx_file(job, path, business_date)
        else:
            job.warn("IMP-005", f"{path.name}: unknown file type - skipped", file=path.name)
            continue
        _archive(path)

    # Freshness check: the nightly run for 1 Dec must have sales up to 30 Nov.
    expected = (business_date - timedelta(days=1)).isoformat()
    latest = query_df("SELECT MAX(sale_date) AS d FROM sales").d[0]
    if latest is None or latest < expected:
        job.error("IMP-002",
                  f"No sales data for {expected}: expected file sales_{expected}.csv was not received. "
                  f"Latest sales date in Syncora is {latest}.",
                  expected_file=f"sales_{expected}.csv", latest_sales_date=latest)
    else:
        job.info(f"Sales data is current up to {latest}")


# =================================================================== job 2: planning

def planning(job: JobRun, business_date: date) -> None:
    previous_total = query_df(
        "SELECT SUM(monthly_forecast) AS t FROM recommendations WHERE location_type = 'DEALER'").t[0]

    plan = run_planning(business_date, run_id=job.run_id)
    job.rows_loaded = len(plan)
    dealers = plan[plan.location_type == "DEALER"]

    # PLN-001: stale input data
    expected = (business_date - timedelta(days=1)).isoformat()
    data_as_of = plan.data_as_of.iloc[0]
    if data_as_of is None or data_as_of < expected:
        job.warn("PLN-001", f"Forecast uses sales only up to {data_as_of} (expected {expected}) - "
                            f"suggested orders may be out of date", data_as_of=data_as_of, expected=expected)

    # PLN-002: an active part nobody seems to sell
    active = dealers[dealers.note.isna()]
    totals = active.groupby("part_id").monthly_forecast.sum()
    for part_id in totals[totals == 0].index:
        job.warn("PLN-002", f"{part_id} has zero forecast at every dealer - no sales history found "
                            f"(new part? check supersession / replaced_by)", part_id=part_id)

    # PLN-003: an order far bigger than the demand it is supposed to cover
    big = dealers[dealers.suggested_qty > BIG_ORDER_FACTOR * dealers.monthly_forecast.clip(lower=1)]
    for r in big.itertuples():
        job.warn("PLN-003", f"{r.part_id} at {r.location_id}: suggested order {r.suggested_qty} is "
                            f"{r.suggested_qty / max(r.monthly_forecast, 1):.0f}x the monthly forecast "
                            f"{r.monthly_forecast:.1f} (pack size {r.pack_size})",
                 part_id=r.part_id, location_id=r.location_id, suggested_qty=r.suggested_qty,
                 monthly_forecast=r.monthly_forecast, pack_size=r.pack_size)

    # PLN-004: the whole forecast jumped compared with the previous run
    new_total = dealers.monthly_forecast.sum()
    if previous_total and abs(new_total - previous_total) / previous_total > FORECAST_JUMP_LIMIT:
        job.warn("PLN-004", f"Total dealer forecast changed from {previous_total:.0f} to {new_total:.0f} "
                            f"({(new_total - previous_total) / previous_total:+.0%}) since the previous run",
                 previous_total=round(previous_total, 1), new_total=round(new_total, 1))

    ordering = int((plan.suggested_qty > 0).sum())
    job.info(f"Planned {len(plan)} part-locations, {ordering} with a suggested order", data_as_of=data_as_of)


# =================================================================== job 3: pricing

def _check_fx_jumps(job: JobRun, business_date: date) -> None:
    """PRC-002: compare each currency's latest rate with the rate before it."""
    for currency in sorted(FX_CURRENCIES):
        rates = query_df(
            "SELECT rate_date, inr_per_unit, source_file FROM exchange_rates "
            "WHERE currency = ? AND rate_date <= ? ORDER BY rate_date DESC LIMIT 2",
            (currency, business_date.isoformat()),
        )
        if len(rates) < 2:
            continue
        new, old = rates.iloc[0], rates.iloc[1]
        change = (new.inr_per_unit - old.inr_per_unit) / old.inr_per_unit
        if abs(change) > FX_JUMP_LIMIT:
            job.warn("PRC-002", f"{currency} rate changed from {old.inr_per_unit} ({old.rate_date}) to "
                                f"{new.inr_per_unit} ({new.rate_date}), {change:+.1%} - please verify",
                     currency=currency, old_rate=old.inr_per_unit, new_rate=new.inr_per_unit,
                     new_rate_date=new.rate_date, source_file=new.source_file)


def pricing(job: JobRun, business_date: date) -> None:
    _check_fx_jumps(job, business_date)
    prices = run_pricing(business_date, run_id=job.run_id)
    for r in prices[prices.status != "OK"].itertuples():
        job.error(r.error_code, f"{r.part_id}: no {r.currency} exchange rate on or before {business_date} "
                                f"- part not priced", part_id=r.part_id, currency=r.currency)
    job.rows_loaded = int((prices.status == "OK").sum())
    job.rows_rejected = int((prices.status != "OK").sum())
    job.info(f"Priced {job.rows_loaded} of {len(prices)} parts")


# =================================================================== job 4: price_export

def price_export(job: JobRun, business_date: date) -> None:
    try:
        rows = export_erp_prices(business_date)
    except Exception as exc:
        previous, _ = erp_export_status()
        job.error("EXP-001",
                  f"ERP price export failed: {type(exc).__name__}: {exc}. "
                  f"The ERP keeps the previous file (exported {previous['exported_at']}).",
                  exception=f"{type(exc).__name__}: {exc}", previous_export=previous['exported_at'],
                  traceback=traceback.format_exc(limit=3))
        return
    job.rows_loaded = rows
    job.info(f"Exported {rows} prices to {config.ERP_EXPORT_FILE}", rows=rows)


# =================================================================== orchestration

JOBS = {
    "import_files": import_files,
    "planning": planning,
    "pricing": pricing,
    "price_export": price_export,
}


def run_job(name: str, business_date: date = config.BUSINESS_DATE) -> tuple[str, str | None]:
    """Run one job with full tracking. Returns (status, error_code). Never raises."""
    job = JobRun(name, business_date)
    try:
        JOBS[name](job, business_date)
    except Exception as exc:   # anything unexpected still ends up in the logs with a traceback
        job.error("JOB-001", f"Unexpected failure in {name}: {type(exc).__name__}: {exc}",
                  traceback=traceback.format_exc())
    return job.finish(), job.error_code


def run_nightly(business_date: date = config.BUSINESS_DATE) -> dict[str, str]:
    """Run all four jobs in order. The 'nightly' job_runs row gets the worst status of its steps."""
    nightly = JobRun("nightly", business_date)
    steps = {}   # job name -> (status, error_code)
    for name in JOBS:
        status, code = run_job(name, business_date)
        steps[name] = (status, code)
        nightly.info(f"Step {name}: {status}" + (f" ({code})" if code else ""), step=name, status=status)

    statuses = [status for status, _ in steps.values()]
    worst = "FAILED" if "FAILED" in statuses else "WARNING" if "WARNING" in statuses else "SUCCESS"
    # The nightly row carries the error code of the first step that had the worst status.
    nightly.first_error_code = next((code for status, code in steps.values() if status == worst and code), None)
    nightly.finish(status=worst, message=", ".join(f"{name}={s}" for name, (s, _) in steps.items()))
    return {name: status for name, (status, _) in steps.items()}


# =================================================================== command line demo

if __name__ == "__main__":
    pd.set_option("display.width", 220)
    pd.set_option("display.max_colwidth", 120)
    results = run_nightly()
    print("Nightly result:", results, "\n")
    print(query_df("SELECT run_id, job_name, status, rows_read, rows_loaded, rows_rejected, error_code, message "
                   "FROM job_runs ORDER BY run_id DESC LIMIT 5").to_string(index=False))
    problems = query_df("SELECT run_id, job_name, level, error_code, message FROM app_logs "
                        "WHERE level IN ('WARN', 'ERROR') AND run_id >= (SELECT MAX(run_id) - 4 FROM job_runs) "
                        "ORDER BY log_id")
    print("\nWarnings / errors in this run:" if len(problems) else "\nNo warnings or errors in this run.")
    if len(problems):
        print(problems.to_string(index=False))
