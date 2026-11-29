"""SQLite storage: raw JSON per endpoint/key plus tidy tables. All writes are upserts."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .parse import Rows, parse_any

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw (
    endpoint   TEXT NOT NULL,
    key        TEXT NOT NULL,          -- YYYY-MM-DD, or activity id for 'activity'
    day        TEXT,                   -- calendar day the payload belongs to
    fetched_at TEXT NOT NULL,
    payload    TEXT NOT NULL,
    PRIMARY KEY (endpoint, key)
);
CREATE INDEX IF NOT EXISTS raw_day ON raw(day);

CREATE TABLE IF NOT EXISTS daily (
    day TEXT PRIMARY KEY,
    steps INTEGER, step_goal INTEGER, distance_m REAL, total_kcal REAL, active_kcal REAL,
    floors_up REAL, intensity_min_moderate INTEGER, intensity_min_vigorous INTEGER,
    resting_hr INTEGER, resting_hr_7d_avg INTEGER, min_hr INTEGER, max_hr INTEGER,
    avg_stress INTEGER, max_stress INTEGER, stress_high_s INTEGER, rest_stress_s INTEGER,
    bb_high INTEGER, bb_low INTEGER, bb_charged INTEGER, bb_drained INTEGER,
    bb_at_wake INTEGER, bb_most_recent INTEGER, bb_start INTEGER, bb_end INTEGER,
    spo2_avg REAL, spo2_low REAL, spo2_sleep_avg REAL,
    resp_waking_avg REAL, resp_sleep_avg REAL, resp_low REAL, resp_high REAL,
    vo2max REAL, fitness_age REAL, training_status TEXT,
    acute_load REAL, chronic_load REAL, acwr REAL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS sleep (
    day TEXT PRIMARY KEY,                -- the morning you woke up
    sleep_start TEXT, sleep_end TEXT, sleep_start_local TEXT, sleep_end_local TEXT,
    total_s INTEGER, deep_s INTEGER, light_s INTEGER, rem_s INTEGER, awake_s INTEGER, nap_s INTEGER,
    score INTEGER, score_qualifier TEXT, feedback TEXT,
    avg_spo2 REAL, low_spo2 REAL, avg_resp REAL, avg_stress REAL,
    avg_overnight_hrv REAL, hrv_status TEXT, resting_hr INTEGER, bb_change INTEGER,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS hrv (
    day TEXT PRIMARY KEY,
    last_night_avg REAL, last_night_5min_high REAL, weekly_avg REAL,
    baseline_low_upper REAL, baseline_balanced_low REAL, baseline_balanced_upper REAL,
    status TEXT, feedback TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS readiness (
    day TEXT PRIMARY KEY,
    score INTEGER, level TEXT, feedback TEXT, input_context TEXT, timestamp TEXT,
    sleep_score INTEGER, sleep_factor_pct REAL, recovery_time_min INTEGER, recovery_factor_pct REAL,
    hrv_factor_pct REAL, hrv_weekly_avg REAL, acute_load REAL, acwr_factor_pct REAL,
    stress_history_factor_pct REAL, sleep_history_factor_pct REAL, latest_score INTEGER,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS activities (
    activity_id INTEGER PRIMARY KEY,
    day TEXT, start_local TEXT, start_gmt TEXT, name TEXT, type TEXT,
    duration_s REAL, moving_s REAL, distance_m REAL, avg_speed_mps REAL,
    avg_hr REAL, max_hr REAL, calories REAL, elevation_gain_m REAL, avg_cadence REAL,
    aerobic_te REAL, anaerobic_te REAL, te_label TEXT, training_load REAL, vo2max REAL,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS activities_day ON activities(day);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, finished_at TEXT, status TEXT,
    days_from TEXT, days_to TEXT, fetched INTEGER, errors INTEGER, message TEXT
);
"""

# Schema migrations, applied in order and tracked with PRAGMA user_version.
# Entry i brings the DB from version i to i+1. Never edit a shipped entry; append a new one.
# v1 is the original schema. It uses CREATE ... IF NOT EXISTS, so databases created before
# versioning existed (user_version 0, tables present) pass through it unchanged.
MIGRATIONS: list[str] = [
    SCHEMA,
    # v2: key/value metadata (e.g. the demo-data marker)
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);",
]
SCHEMA_VERSION = len(MIGRATIONS)


def migrate(conn: sqlite3.Connection) -> int:
    """Bring the DB up to SCHEMA_VERSION. Returns the version it started at."""
    start = conn.execute("PRAGMA user_version").fetchone()[0]
    if start > SCHEMA_VERSION:
        raise RuntimeError(
            f"garmin.db is schema v{start}, newer than this watch-health (v{SCHEMA_VERSION}); upgrade the tool"
        )
    for v in range(start, SCHEMA_VERSION):
        conn.executescript(MIGRATIONS[v])
        conn.execute(f"PRAGMA user_version = {v + 1}")
        conn.commit()
    return start


def write_snapshot(conn: sqlite3.Connection, path: Path) -> None:
    """VACUUM INTO a temp file, then atomically replace the snapshot (readers never see half)."""
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    conn.commit()
    conn.execute("VACUUM INTO ?", (str(tmp),))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def connect_readonly(p_db: Path, snapshot: Path, writable_dir: bool) -> sqlite3.Connection:
    """Read-only connection. On a read-only mount, open the snapshot as immutable (no -wal/-shm)."""
    if writable_dir:
        return connect(p_db, readonly=True)
    target = snapshot if snapshot.exists() else p_db
    conn = sqlite3.connect(f"file:{target}?mode=ro&immutable=1", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.OperationalError:  # read-only connection to a DB that predates the meta table
        return None
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM meta WHERE key = ?", (key,))
    else:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


PRIMARY_KEYS = {
    "daily": "day",
    "sleep": "day",
    "hrv": "day",
    "readiness": "day",
    "activities": "activity_id",
}


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        conn = sqlite3.connect(path, timeout=30)
        if new:
            os.chmod(path, 0o600)
        conn.execute("PRAGMA journal_mode=WAL")
        migrate(conn)
    conn.row_factory = sqlite3.Row
    return conn


def upsert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    """Insert or update one row. A None value never overwrites a stored value, so
    several endpoints can each fill their own columns of the same day."""
    pk = PRIMARY_KEYS[table]
    if row.get(pk) is None:
        return
    row = {**row, "updated_at": now_iso()}
    cols = list(row)
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{c} = COALESCE(excluded.{c}, {table}.{c})" for c in cols if c != pk)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) ON CONFLICT({pk}) DO UPDATE SET {updates}",
        [row[c] for c in cols],
    )


def apply_rows(conn: sqlite3.Connection, rows: Rows) -> int:
    n = 0
    for table, items in rows.items():
        for r in items:
            upsert(conn, table, r)
            n += 1
    return n


def store_raw(conn: sqlite3.Connection, endpoint: str, key: str, payload: Any, day: str | None = None) -> bool:
    """Save raw JSON and update tidy tables. Returns False when payload is empty."""
    if payload is None or payload == {} or payload == []:
        return False
    conn.execute(
        "INSERT INTO raw (endpoint, key, day, fetched_at, payload) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(endpoint, key) DO UPDATE SET day=excluded.day, "
        "fetched_at=excluded.fetched_at, payload=excluded.payload",
        (endpoint, key, day or key, now_iso(), json.dumps(payload, separators=(",", ":"))),
    )
    apply_rows(conn, parse_any(endpoint, key, payload))
    return True


def reparse_all(conn: sqlite3.Connection) -> int:
    """Rebuild tidy tables from raw JSON (after a parser change)."""
    n = 0
    for r in conn.execute("SELECT endpoint, key, payload FROM raw ORDER BY endpoint, key").fetchall():
        n += apply_rows(conn, parse_any(r["endpoint"], r["key"], json.loads(r["payload"])))
    conn.commit()
    return n


def iter_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
