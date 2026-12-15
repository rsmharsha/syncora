"""Rebuild the Syncora database from scratch.

    python scripts/setup_db.py

Steps:
  1. Drop every table and re-create them from db/schema.sql
  2. Load the seed CSVs from data/seed/ and the sample ticket history
  3. Reset the runtime folders: copy "tonight's" files from data/seed/inbound/
     into data/inbound/ (as if SAP had just dropped them) and clear old exports.
  4. Run the first nightly job (import -> planning -> pricing -> ERP export),
     so the app opens with forecasts, prices and job history ready.

Safe to run as often as you like - it always returns to the same clean state.
"""
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import syncora" when run as a script
from syncora import config  # noqa: E402

# Parents before children, so foreign keys always point at existing rows.
SEED_TABLES = [
    "suppliers", "locations", "parts", "stock", "price_rules",
    "competitor_prices", "exchange_rates", "sales", "kb_articles",
]


def drop_all_tables(conn: sqlite3.Connection) -> None:
    """Drop tables instead of deleting the .db file - works even if the Streamlit app has it open."""
    conn.execute("PRAGMA foreign_keys = OFF")
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    for (name,) in tables:
        conn.execute(f'DROP TABLE IF EXISTS "{name}"')
    conn.commit()


def load_seed(conn: sqlite3.Connection) -> None:
    loaded_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for table in SEED_TABLES:
        df = pd.read_csv(config.SEED_DIR / f"{table}.csv")
        if table == "sales":
            # History was originally received as one file per day - record that lineage.
            df["source_file"] = "sales_" + df["sale_date"] + ".csv"
            df["loaded_at"] = loaded_at
        if table == "exchange_rates":
            df["source_file"] = "seed"
        df.to_sql(table, conn, if_exists="append", index=False)
        print(f"  {table:<18} {len(df):>7,} rows")


def reset_runtime_folders() -> None:
    """Empty data/inbound (keep .gitkeep), copy tonight's files in, clear data/outbound and the SAP outbox."""
    config.INBOUND_DIR.mkdir(parents=True, exist_ok=True)
    for item in config.INBOUND_DIR.iterdir():
        if item.name == ".gitkeep":
            continue
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    for f in sorted(config.SEED_INBOUND_DIR.glob("*.csv")):
        shutil.copy(f, config.INBOUND_DIR / f.name)
        print(f"  inbound file ready: data/inbound/{f.name}")
    shutil.rmtree(config.OUTBOUND_DIR, ignore_errors=True)
    config.OUTBOUND_DIR.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(config.SAP_OUTBOX_DIR, ignore_errors=True)   # files held back by failure scenario 2


def main(run_nightly: bool = True) -> None:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    print(f"Rebuilding {config.DB_PATH}")
    conn = sqlite3.connect(config.DB_PATH)
    try:
        drop_all_tables(conn)
        conn.executescript(config.SCHEMA_PATH.read_text(encoding="utf-8"))
        load_seed(conn)
        conn.commit()
    finally:
        conn.close()
    from syncora.sample_tickets import load_history   # imported here: needs the DB to exist
    print(f"  {'tickets':<18} {len(load_history()):>7,} rows (sample history)")
    from syncora.knowledge import index_all_runbooks
    print(f"  {'kb_articles':<18} {index_all_runbooks():>7,} runbooks from docs/runbooks re-indexed")
    reset_runtime_folders()

    if run_nightly:
        from syncora.jobs import run_nightly as nightly   # imported here: needs the DB to exist
        print(f"Running the first nightly job for business date {config.BUSINESS_DATE} ...")
        for job, status in nightly().items():
            print(f"  {job:<14} {status}")
    print("Done.")


if __name__ == "__main__":
    main()
