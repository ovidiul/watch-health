"""Mirror the tidy tables into InfluxDB 2 (for Grafana).

Optional: enabled when INFLUX_URL, INFLUX_ORG, INFLUX_BUCKET and INFLUX_TOKEN are set in
the environment or in config.env (see config.py). The token never goes in the repo or the logs.

Points (one per day per measurement, timestamped at 12:00 UTC of the calendar day so
the day doesn't shift in most time zones; activities at their start time):
  garmin_daily, garmin_sleep, garmin_hrv, garmin_readiness   (fields = numeric columns,
  plus a few string fields such as status/qualifier)
  garmin_activity  tag type, fields = numeric columns + name
Writing the same day again overwrites the same point, so re-syncs are idempotent.
"""

from __future__ import annotations

import logging
import math
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger("watch_health.influx")

DAY_TABLES = {
    "daily": "garmin_daily",
    "sleep": "garmin_sleep",
    "hrv": "garmin_hrv",
    "readiness": "garmin_readiness",
}
STRING_FIELDS = {
    "daily": {"training_status"},
    "sleep": {"score_qualifier", "hrv_status", "feedback"},
    "hrv": {"status", "feedback"},
    "readiness": {"level", "feedback", "input_context"},
}
SKIP = {
    "day",
    "updated_at",
    "timestamp",
    "sleep_start",
    "sleep_end",
    "sleep_start_local",
    "sleep_end_local",
    "activity_id",
    "start_local",
    "start_gmt",
}


def load_config() -> dict[str, str] | None:
    """INFLUX_URL, INFLUX_ORG, INFLUX_BUCKET, INFLUX_TOKEN (or INFLUX_TOKEN_FILE) from the environment
    (config.env is loaded into it at startup). None (mirror off) unless all four are set."""
    cfg = {k: os.environ.get(k, "").strip() for k in ("INFLUX_URL", "INFLUX_ORG", "INFLUX_BUCKET", "INFLUX_TOKEN")}
    token_file = os.environ.get("INFLUX_TOKEN_FILE", "").strip()
    if not cfg["INFLUX_TOKEN"] and token_file:  # Docker: a bucket-scoped token written by influx-init
        try:
            cfg["INFLUX_TOKEN"] = Path(token_file).read_text().strip()
        except OSError:
            pass
    return cfg if all(cfg.values()) else None


def _one_line(v: str) -> str:
    return v.replace("\r", " ").replace("\n", " ")


def _esc_tag(v: str) -> str:
    v = _one_line(v)
    return v.replace("\\", "\\\\").replace(",", r"\,").replace(" ", r"\ ").replace("=", r"\=")


def _field(v: Any) -> str | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return repr(f) if math.isfinite(f) else None  # floats everywhere; Influx rejects NaN/Inf
    s = _one_line(str(v)).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _line(measurement: str, tags: dict[str, str], fields: dict[str, Any], ts_s: int) -> str | None:
    fs = []
    for k, v in fields.items():
        enc = _field(v)
        if enc is not None:
            fs.append(f"{k}={enc}")
    if not fs:
        return None
    tag = "".join(f",{k}={_esc_tag(v)}" for k, v in sorted(tags.items()) if v)
    return f"{measurement}{tag} {','.join(fs)} {ts_s}"


def day_ts(day: str) -> int:
    d = datetime.fromisoformat(day).replace(hour=12, tzinfo=UTC)
    return int(d.timestamp())


def lines_for(conn: sqlite3.Connection, start: str, end: str) -> list[str]:
    out: list[str] = []
    for table, meas in DAY_TABLES.items():
        strings = STRING_FIELDS[table]
        for r in conn.execute(f"SELECT * FROM {table} WHERE day BETWEEN ? AND ?", (start, end)):
            row = dict(r)
            fields = {
                k: v
                for k, v in row.items()
                if k not in SKIP and (isinstance(v, (int, float)) or (k in strings and v is not None))
            }
            if table == "sleep":
                for k in ("total_s", "deep_s", "light_s", "rem_s", "awake_s"):
                    if isinstance(row.get(k), (int, float)):
                        fields[k.replace("_s", "_h")] = round(row[k] / 3600, 3)
            ln = _line(meas, {}, fields, day_ts(row["day"]))
            if ln:
                out.append(ln)
    for r in conn.execute("SELECT * FROM activities WHERE day BETWEEN ? AND ?", (start, end)):
        row = dict(r)
        fields = {k: v for k, v in row.items() if k not in SKIP and isinstance(v, (int, float))}
        fields["name"] = row.get("name") or ""
        fields["activity_id"] = str(row["activity_id"])
        try:
            ts = int(datetime.fromisoformat(str(row["start_gmt"])).replace(tzinfo=UTC).timestamp())
        except (TypeError, ValueError):
            ts = day_ts(row["day"])
        ln = _line("garmin_activity", {"type": row.get("type") or "unknown"}, fields, ts)
        if ln:
            out.append(ln)
    return out


def write(conn: sqlite3.Connection, start: str, end: str, cfg: dict[str, str] | None = None) -> int:
    """Write [start, end] to Influx. Returns points written; 0 when not configured."""
    cfg = cfg or load_config()
    if not cfg:
        return 0
    lines = lines_for(conn, start, end)
    for i in range(0, len(lines), 2000):
        r = requests.post(
            f"{cfg['INFLUX_URL'].rstrip('/')}/api/v2/write",
            params={"org": cfg["INFLUX_ORG"], "bucket": cfg["INFLUX_BUCKET"], "precision": "s"},
            headers={"Authorization": f"Token {cfg['INFLUX_TOKEN']}", "Content-Type": "text/plain; charset=utf-8"},
            data="\n".join(lines[i : i + 2000]).encode(),
            timeout=30,
        )
        if r.status_code >= 300:
            raise RuntimeError(f"influx write failed: HTTP {r.status_code} {r.text[:200]}")
    log.info("influx: wrote %d points for %s..%s", len(lines), start, end)
    return len(lines)


MEASUREMENTS = (*DAY_TABLES.values(), "garmin_activity")


def delete_range(start: str, end: str, cfg: dict[str, str] | None = None) -> int:
    """Delete this tool's measurements for the days [start, end] (used to remove demo data).
    Returns the number of measurements cleared; 0 when Influx isn't configured."""
    cfg = cfg or load_config()
    if not cfg:
        return 0
    for meas in MEASUREMENTS:
        r = requests.post(
            f"{cfg['INFLUX_URL'].rstrip('/')}/api/v2/delete",
            params={"org": cfg["INFLUX_ORG"], "bucket": cfg["INFLUX_BUCKET"]},
            headers={"Authorization": f"Token {cfg['INFLUX_TOKEN']}"},
            json={"start": f"{start}T00:00:00Z", "stop": f"{end}T23:59:59Z", "predicate": f'_measurement="{meas}"'},
            timeout=30,
        )
        if r.status_code >= 300:
            raise RuntimeError(f"influx delete failed: HTTP {r.status_code} {r.text[:200]}")
    return len(MEASUREMENTS)
