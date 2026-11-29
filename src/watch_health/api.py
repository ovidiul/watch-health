"""The read API: one implementation behind both the CLI read commands and the MCP tools.

Every function takes an open read-only SQLite connection and returns plain JSON-able data.
Nothing here touches the network or writes. Text coming from Garmin or the user (activity
names, feedback phrases) is sanitised by ``queries`` (control characters stripped, 100-char cap).

Output envelope (CLI JSON and documented in AGENTS.md)::

    {"schema": "watch-health.<view>/1", "generated_at": ISO-8601 UTC, "timezone": "Area/City",
     "today": "YYYY-MM-DD", ...view fields...}

Schemas are versioned: fields may be added within /1, never renamed or removed.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import queries as q
from .config import local_tz, today

SCHEMA_VERSION = 1
VIEWS = ("today", "summary", "sleep", "hrv", "body-battery", "readiness", "activities", "compare", "context")


def envelope(view: str, **fields: Any) -> dict[str, Any]:
    return {
        "schema": f"watch-health.{view}/{SCHEMA_VERSION}",
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "timezone": str(local_tz()),
        "today": today().isoformat(),
        **fields,
    }


def days_range(days: int | None, start: str | None, end: str | None, default: int) -> tuple[str, str]:
    """--days N (ending at --end or today), or an explicit --start/--end."""
    if start or end:
        return q.resolve_range(start, end, days or default)
    return q.resolve_range(None, None, days or default)


def _latest(conn: sqlite3.Connection, table: str, day: str) -> dict[str, Any] | None:
    if table not in q.DAY_TABLES:  # fixed names only; never interpolate input
        raise ValueError(f"unknown table {table!r}")
    rows = q._rows(conn, f"SELECT * FROM {table} WHERE day <= ? ORDER BY day DESC LIMIT 1", (day,))
    return rows[0] if rows else None


def today_view(conn: sqlite3.Connection, day: date | None = None) -> dict[str, Any]:
    """Last night's sleep and HRV, today's (partial) daily numbers and the latest workout.
    Each part says which day it is from (`day`), so stale data is visible."""
    d = (day or today()).isoformat()
    sleep = _latest(conn, "sleep", d)
    hrv = _latest(conn, "hrv", d)
    daily = _latest(conn, "daily", d)
    readiness = _latest(conn, "readiness", d)
    acts = q.activities(conn, (date.fromisoformat(d) - timedelta(days=365)).isoformat(), d, None, 1)
    out: dict[str, Any] = {"day": d}
    if sleep:
        out["sleep"] = {
            "day": sleep["day"],
            "score": sleep.get("score"),
            "hours": round(sleep["total_s"] / 3600, 2) if sleep.get("total_s") else None,
            "deep_min": q._min(sleep.get("deep_s")),
            "rem_min": q._min(sleep.get("rem_s")),
            "start_local": sleep.get("sleep_start_local"),
            "end_local": sleep.get("sleep_end_local"),
        }
    if hrv:
        out["hrv"] = {
            k: hrv.get(k)
            for k in (
                "day",
                "last_night_avg",
                "weekly_avg",
                "baseline_balanced_low",
                "baseline_balanced_upper",
                "status",
            )
        }
    if daily:
        out["daily"] = {
            k: daily.get(k)
            for k in (
                "day",
                "resting_hr",
                "bb_at_wake",
                "bb_most_recent",
                "avg_stress",
                "steps",
                "vo2max",
                "training_status",
            )
        }
    if readiness:
        out["readiness"] = {k: readiness.get(k) for k in ("day", "score", "level")}
    if acts:
        a = acts[0]
        out["last_activity"] = {
            k: a.get(k) for k in ("day", "name", "type", "minutes", "km", "avg_hr", "training_load", "aerobic_te")
        }
    return q._strip(out)


def summary(conn: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    return q.daily_summary(conn, start, end)


def sleep(conn: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    rows = q.table_range(conn, "sleep", start, end)
    for r in rows:
        if r.get("total_s"):
            r["hours"] = round(r["total_s"] / 3600, 2)
    return rows


def hrv(conn: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    return q.table_range(conn, "hrv", start, end)


def body_battery(conn: sqlite3.Connection, start: str, end: str, samples: bool = False) -> list[dict[str, Any]]:
    return q.body_battery(conn, start, end, samples)


def readiness(conn: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    return q.table_range(conn, "readiness", start, end)


def activities(
    conn: sqlite3.Connection, start: str, end: str, activity_type: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    return q.activities(conn, start, end, activity_type, limit)


def compare(
    conn: sqlite3.Connection,
    metrics: list[str] | None = None,
    recent_days: int = 7,
    baseline_days: int = 28,
    end: str | None = None,
) -> dict[str, Any]:
    recent_days = max(1, min(recent_days, 90))
    baseline_days = max(2, min(baseline_days, 365))
    return q.trend(conn, metrics, recent_days, baseline_days, end)


def context(conn: sqlite3.Connection, days: int = 7) -> dict[str, Any]:
    """One compact snapshot for an agent: today, last N days, recent vs baseline, recent workouts."""
    s, e = q.resolve_range(None, None, days)
    cmp = compare(conn)
    flagged = {k: v for k, v in cmp.get("metrics", {}).items() if v.get("direction")}
    return {
        "today_view": today_view(conn),
        "window_days": days,
        "recent_days": [_compact_day(d) for d in summary(conn, s, e)],
        "compare": {
            "recent": cmp.get("recent"),
            "baseline": cmp.get("baseline"),
            "flagged": flagged,
            "garmin_hrv_baseline": cmp.get("garmin_hrv_baseline"),
        },
        "activities": [
            {k: a.get(k) for k in ("day", "name", "type", "minutes", "km", "avg_hr", "training_load") if a.get(k)}
            for a in activities(conn, s, e, None, 10)
        ],
    }


def _compact_day(d: dict[str, Any]) -> dict[str, Any]:
    sl, hv = d.get("sleep") or {}, d.get("hrv") or {}
    out = {
        "day": d["day"],
        "sleep_score": sl.get("score"),
        "sleep_h": sl.get("hours"),
        "hrv": hv.get("last_night_avg"),
        "hrv_status": hv.get("status"),
        "resting_hr": d.get("resting_hr"),
        "bb_at_wake": d.get("bb_at_wake"),
        "stress": d.get("avg_stress"),
        "steps": d.get("steps"),
    }
    return {k: v for k, v in out.items() if v is not None}
