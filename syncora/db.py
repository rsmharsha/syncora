"""Tiny SQLite helpers used by every module.

Usage:
    from syncora.db import connect, query_df

    with connect() as conn:                 # read-write, commits on success
        conn.execute("UPDATE ...")

    df = query_df("SELECT * FROM parts")    # read-only, returns a pandas DataFrame
"""
import sqlite3
from contextlib import contextmanager

import pandas as pd

from syncora import config


def get_conn(read_only: bool = False) -> sqlite3.Connection:
    """Open a connection. read_only=True opens the file in SQLite's read-only mode,
    so even a buggy query physically cannot change data."""
    # config.DB_PATH is read at call time so tests can point it at a temporary database.
    if read_only:
        conn = sqlite3.connect(f"file:{config.DB_PATH.as_posix()}?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row          # rows behave like dicts: row["part_id"]
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def connect(read_only: bool = False):
    """Context manager: commit if the block succeeds, roll back if it raises, always close."""
    conn = get_conn(read_only)
    try:
        yield conn
        if not read_only:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query_df(sql: str, params: tuple | dict = ()) -> pd.DataFrame:
    """Run a SELECT and return the result as a DataFrame (read-only connection)."""
    with connect(read_only=True) as conn:
        return pd.read_sql_query(sql, conn, params=params)
