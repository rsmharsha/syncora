"""Master data changes with an audit trail.

Every change to master data goes through here so it lands in master_data_changes:
who changed which field of which record, from what, to what, and when.
"""
from datetime import datetime

import pandas as pd

from syncora.db import connect, query_df

EDITABLE_PART_FIELDS = {"description", "part_class", "pack_size", "lead_time_days",
                        "unit_cost", "currency", "supplier_id", "replaced_by"}


def record_change(conn, table: str, record_id: str, field: str, old, new, changed_by: str) -> None:
    conn.execute(
        "INSERT INTO master_data_changes (changed_at, table_name, record_id, field, old_value, new_value, changed_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), table, record_id, field,
         None if old is None else str(old), None if new is None else str(new), changed_by),
    )


def update_part(part_id: str, field: str, new_value, changed_by: str) -> None:
    """Change one field of one part and log the change."""
    if field not in EDITABLE_PART_FIELDS:   # the field name goes into SQL, so only allow known columns
        raise ValueError(f"Field '{field}' cannot be edited")
    with connect() as conn:
        row = conn.execute(f"SELECT {field} FROM parts WHERE part_id = ?", (part_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown part '{part_id}'")
        conn.execute(f"UPDATE parts SET {field} = ? WHERE part_id = ?", (new_value, part_id))
        record_change(conn, "parts", part_id, field, row[0], new_value, changed_by)


def recent_changes(limit: int = 50) -> pd.DataFrame:
    return query_df("SELECT * FROM master_data_changes ORDER BY change_id DESC LIMIT ?", (limit,))
