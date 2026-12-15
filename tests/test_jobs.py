"""Key tests for the nightly jobs, validation and logging."""
from datetime import date

from syncora import config
from syncora.db import connect, query_df
from syncora.jobs import run_job, run_nightly, validate_sales_row

PARTS, DEALERS, BD = {"FLT-OIL-001"}, {"DLR-DELHI"}, date(2026, 12, 1)


def test_validate_sales_row():
    ok = {"sale_date": "2026-11-30", "location_id": "DLR-DELHI", "part_id": "FLT-OIL-001", "qty": "3"}
    assert validate_sales_row(ok, PARTS, DEALERS, BD) is None
    assert "unknown part" in validate_sales_row({**ok, "part_id": "XXX"}, PARTS, DEALERS, BD)
    assert "unknown dealer" in validate_sales_row({**ok, "location_id": "RWH-NORTH"}, PARTS, DEALERS, BD)
    assert "positive whole number" in validate_sales_row({**ok, "qty": "-2"}, PARTS, DEALERS, BD)
    assert "invalid sale_date" in validate_sales_row({**ok, "sale_date": "30/11/2026"}, PARTS, DEALERS, BD)
    assert "future" in validate_sales_row({**ok, "sale_date": "2026-12-05"}, PARTS, DEALERS, BD)


def test_nightly_happy_path(fresh_db):
    results = run_nightly()
    assert set(results.values()) == {"SUCCESS"}
    assert query_df("SELECT MAX(sale_date) AS d FROM sales").d[0] == "2026-11-30"
    assert list(config.INBOUND_DIR.glob("*.csv")) == []                 # files were archived
    assert len(list(config.ARCHIVE_DIR.glob("*.csv"))) == 1   # tonight's FX file
    assert (config.OUTBOUND_DIR / config.ERP_EXPORT_FILE).exists()


def test_bad_rows_rejected_and_duplicates_flagged(fresh_db):
    (config.INBOUND_DIR / "sales_2026-11-30_extra.csv").write_text(
        "sale_date,location_id,part_id,qty\n"
        "2026-11-29,DLR-DELHI,FLT-OIL-001,4\n"      # valid, but 29 Nov is already loaded -> duplicate
        "2026-11-29,DLR-DELHI,NOPE-001,1\n"         # unknown part
        "2026-11-29,DLR-DELHI,FLT-OIL-001,-1\n"     # negative qty
    )
    status, _ = run_job("import_files")
    run = query_df("SELECT * FROM job_runs WHERE job_name = 'import_files'").iloc[-1]
    codes = set(query_df("SELECT error_code FROM app_logs WHERE run_id = ?", (int(run.run_id),)).error_code.dropna())

    assert status == "WARNING"
    assert {"IMP-003", "IMP-004"} <= codes
    assert run.rows_rejected == 2


def test_missing_sales_file_gives_stale_forecast(fresh_db):
    with connect() as conn:   # SAP never sent yesterday's file
        conn.execute("DELETE FROM sales WHERE sale_date = '2026-11-30'")
    results = run_nightly()
    assert results["import_files"] == "FAILED"
    assert results["planning"] == "WARNING"
    codes = set(query_df("SELECT error_code FROM app_logs").error_code.dropna())
    assert {"IMP-002", "PLN-001"} <= codes
