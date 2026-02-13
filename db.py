"""SQLite helpers for earthquake event persistence."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = DATA_DIR / "earthquakes.db"
STATUS_VALUES = {"new", "processing", "done", "error"}


def _resolve_db_path(db_path: Optional[str] = None) -> Path:
    path = Path(db_path or os.getenv("DB_PATH", DEFAULT_DB_PATH))
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()
    return path


def init_db(db_path: Optional[str] = None) -> Path:
    """Ensure the database file exists and schema is applied."""
    path = _resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    schema_path = BASE_DIR / "schema.sql"
    schema_sql = schema_path.read_text()
    with sqlite3.connect(path) as conn:
        conn.executescript(schema_sql)
    return path


def get_connection(db_path: Optional[str] = None) -> sqlite3.Connection:
    """Return a SQLite connection with row factory configured."""
    path = _resolve_db_path(db_path)
    if not path.exists():
        init_db(db_path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def upsert_event(conn: sqlite3.Connection, event: Dict[str, Any]) -> str:
    """Insert or update an event. Returns 'inserted' or 'updated'."""
    insert_sql = """
        INSERT OR IGNORE INTO events (
            event_id, time_utc, latitude, longitude, depth_km,
            magnitude, mag_type, place, url, status, raw_json
        ) VALUES (
            :event_id, :time_utc, :latitude, :longitude, :depth_km,
            :magnitude, :mag_type, :place, :url, :status, :raw_json
        )
    """
    update_sql = """
        UPDATE events SET
            time_utc = :time_utc,
            latitude = :latitude,
            longitude = :longitude,
            depth_km = :depth_km,
            magnitude = :magnitude,
            mag_type = :mag_type,
            place = :place,
            url = :url,
            raw_json = :raw_json,
            updated_at = CURRENT_TIMESTAMP
        WHERE event_id = :event_id
    """
    insert_cur = conn.execute(insert_sql, event)
    if insert_cur.rowcount:
        return "inserted"
    conn.execute(update_sql, event)
    return "updated"


def get_events_by_status(
    conn: sqlite3.Connection, status: str, limit: Optional[int] = None
) -> List[sqlite3.Row]:
    _validate_status(status)
    sql = "SELECT * FROM events WHERE status = ? ORDER BY time_utc"
    params: Iterable[Any] = (status,)
    if limit is not None:
        sql += " LIMIT ?"
        params = (status, limit)
    cur = conn.execute(sql, params)
    return cur.fetchall()


def update_event_status(
    conn: sqlite3.Connection, event_id: str, status: str
) -> None:
    _validate_status(status)
    conn.execute(
        "UPDATE events SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE event_id = ?",
        (status, event_id),
    )


def get_latest_event_time(conn: sqlite3.Connection) -> Optional[str]:
    cur = conn.execute("SELECT MAX(time_utc) AS latest FROM events")
    row = cur.fetchone()
    return row["latest"] if row and row["latest"] else None


def _validate_status(status: str) -> None:
    if status not in STATUS_VALUES:
        raise ValueError(f"Invalid status '{status}'. Must be one of {sorted(STATUS_VALUES)}")


__all__ = [
    "DATA_DIR",
    "DEFAULT_DB_PATH",
    "STATUS_VALUES",
    "get_connection",
    "get_events_by_status",
    "get_latest_event_time",
    "init_db",
    "update_event_status",
    "upsert_event",
]
