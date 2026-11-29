"""Read-only queries over the SQLite DB, shared by the MCP server and tests."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import date, timedelta
from statistics import mean, pstdev
from typing import Any

from . import db
from .config import today

MAX_DAYS = 400


class BadDate(ValueError):
    pass


def parse_day(value: str, name: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise BadDate(f"{name} must be a date like 2025-01-31 (YYYY-MM-DD), got {value!r}") from None


def resolve_range(start: str | None, end: str | None, default_days: int = 7) -> tuple[str, str]:
    """Dates are YYYY-MM-DD. Missing end = today (user's time zone); missing start =
    end - default_days + 1. Raises BadDate with a readable message."""
    e = parse_day(end, "end_date") if end else today()
    s = parse_day(start, "start_date") if start else e - timedelta(days=default_days - 1)
    if s > e:
        s, e = e, s
    if (e - s).days > MAX_DAYS:
        s = e - timedelta(days=MAX_DAYS)
    return s.isoformat(), e.isoformat()


TEXT_CAP = 100
DAY_TABLES = ("daily", "sleep", "hrv", "readiness")


def clean_text(value: str, cap: int = TEXT_CAP) -> str:
    """Strip control/format characters and cap length. Activity names and Garmin feedback are
    free text that ends up in an AI agent's context; keep them short and inert."""
    s = "".join(ch for ch in value if unicodedata.category(ch)[0] != "C" or ch == " ")
    s = " ".join(s.split())
    return s if len(s) <= cap else s[: cap - 1] + "…"


def clean(value: Any) -> Any:
    return clean_text(value) if isinstance(value, str) else value


def _rows(conn: sqlite3.Connection, sql: str, params: tuple) -> list[dict[str, Any]]:
    return [
        {k: clean(v) for k, v in dict(r).items() if v is not None and k != "updated_at"}
        for r in conn.execute(sql, params)
    ]


def table_range(conn: sqlite3.Connection, table: str, start: str, end: str) -> list[dict[str, Any]]:
    if table not in DAY_TABLES:  # table names can't be SQL parameters; never interpolate anything else
        raise ValueError(f"unknown table {table!r}")
    return _rows(conn, f"SELECT * FROM {table} WHERE day BETWEEN ? AND ? ORDER BY day", (start, end))


def daily_summary(conn: sqlite3.Connection, start: str, end: str) -> list[dict[str, Any]]:
    """One merged record per day: daily metrics + sleep + HRV + readiness + activity count."""
    by_day: dict[str, dict[str, Any]] = {}
    for r in table_range(conn, "daily", start, end):
        by_day.setdefault(r["day"], {"day": r["day"]}).update({k: v for k, v in r.items() if k != "day"})
    for r in table_range(conn, "sleep", start, end):
        d = by_day.setdefault(r["day"], {"day": r["day"]})
        d["sleep"] = {
            "score": r.get("score"),
            "qualifier": r.get("score_qualifier"),
            "hours": round(r["total_s"] / 3600, 2) if r.get("total_s") else None,
            "deep_min": _min(r.get("deep_s")),
            "light_min": _min(r.get("light_s")),
            "rem_min": _min(r.get("rem_s")),
            "awake_min": _min(r.get("awake_s")),
            "start_local": r.get("sleep_start_local"),
            "end_local": r.get("sleep_end_local"),
        }
    for r in table_range(conn, "hrv", start, end):
        d = by_day.setdefault(r["day"], {"day": r["day"]})
        d["hrv"] = {
            k: r.get(k)
            for k in ("last_night_avg", "weekly_avg", "status", "baseline_balanced_low", "baseline_balanced_upper")
        }
    for r in table_range(conn, "readiness", start, end):
        d = by_day.setdefault(r["day"], {"day": r["day"]})
        d["training_readiness"] = {k: r.get(k) for k in ("score", "level", "feedback", "recovery_time_min")}
    for r in conn.execute(
        "SELECT day, COUNT(*) n, SUM(duration_s) dur, SUM(distance_m) dist FROM activities "
        "WHERE day BETWEEN ? AND ? GROUP BY day",
        (start, end),
    ):
        d = by_day.setdefault(r["day"], {"day": r["day"]})
        d["activities"] = {"count": r["n"], "minutes": _min(r["dur"]), "km": round((r["dist"] or 0) / 1000, 2)}
    return [_strip(by_day[k]) for k in sorted(by_day)]


def _min(sec: Any) -> int | None:
    return round(sec / 60) if isinstance(sec, (int, float)) else None


def _strip(d: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            v = {kk: vv for kk, vv in v.items() if vv is not None}
            if not v:
                continue
        if v is not None:
            out[k] = v
    return out


def body_battery(conn: sqlite3.Connection, start: str, end: str, samples: bool = False) -> list[dict[str, Any]]:
    out = _rows(
        conn,
        "SELECT day, bb_high, bb_low, bb_charged, bb_drained, bb_at_wake, bb_start, bb_end, bb_most_recent "
        "FROM daily WHERE day BETWEEN ? AND ? ORDER BY day",
        (start, end),
    )
    if samples:
        raw = {
            r["key"]: json.loads(r["payload"])
            for r in conn.execute(
                "SELECT key, payload FROM raw WHERE endpoint='body_battery' AND key BETWEEN ? AND ?", (start, end)
            )
        }
        for row in out:
            entry = raw.get(row["day"])
            entry = entry[0] if isinstance(entry, list) and entry else entry
            vals = (entry or {}).get("bodyBatteryValuesArray") or []
            # [epoch_ms, level] pairs; long arrays thinned to keep replies small
            pairs = [[v[0], v[2] if len(v) >= 3 else v[1]] for v in vals if isinstance(v, list) and len(v) >= 2]
            step = max(1, len(pairs) // 96)
            row["samples"] = pairs[::step]
    return out


def activities(
    conn: sqlite3.Connection, start: str, end: str, type_filter: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM activities WHERE day BETWEEN ? AND ?"
    params: list[Any] = [start, end]
    if type_filter:
        sql += " AND type LIKE ?"
        params.append(f"%{type_filter}%")
    sql += " ORDER BY start_local DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    rows = _rows(conn, sql, tuple(params))
    for r in rows:
        if r.get("distance_m"):
            r["km"] = round(r["distance_m"] / 1000, 2)
        if r.get("duration_s"):
            r["minutes"] = round(r["duration_s"] / 60, 1)
        if r.get("avg_speed_mps") and r.get("type", "").find("run") >= 0:
            sec_per_km = 1000 / r["avg_speed_mps"]
            r["pace_per_km"] = f"{int(sec_per_km // 60)}:{int(sec_per_km % 60):02d}"
    return rows


# Metrics the trend tool understands: name -> (table, column, higher_is_better)
TREND_METRICS: dict[str, tuple[str, str, bool | None]] = {
    "resting_hr": ("daily", "resting_hr", False),
    "hrv": ("hrv", "last_night_avg", True),
    "sleep_score": ("sleep", "score", True),
    "sleep_hours": ("sleep", "total_s", True),
    "deep_sleep": ("sleep", "deep_s", True),
    "rem_sleep": ("sleep", "rem_s", True),
    "body_battery_high": ("daily", "bb_high", True),
    "body_battery_at_wake": ("daily", "bb_at_wake", True),
    "avg_stress": ("daily", "avg_stress", False),
    "training_readiness": ("readiness", "score", True),
    "steps": ("daily", "steps", None),
    "spo2": ("daily", "spo2_avg", True),
    "respiration": ("daily", "resp_waking_avg", None),
    "vo2max": ("daily", "vo2max", True),
}


def trend(
    conn: sqlite3.Connection, metrics: list[str] | None, recent_days: int, baseline_days: int, end: str | None
) -> dict[str, Any]:
    """Average of the last ``recent_days`` vs the ``baseline_days`` before them. Without an
    explicit end, the window ends YESTERDAY: today's steps, stress and Body Battery are still
    partial and would drag the recent average down."""
    e = parse_day(end, "end_date") if end else today() - timedelta(days=1)
    r_start = e - timedelta(days=recent_days - 1)
    b_end = r_start - timedelta(days=1)
    b_start = b_end - timedelta(days=baseline_days - 1)
    names = metrics or list(TREND_METRICS)
    out: dict[str, Any] = {
        "recent": [r_start.isoformat(), e.isoformat()],
        "baseline": [b_start.isoformat(), b_end.isoformat()],
        "metrics": {},
    }
    for name in names:
        if name not in TREND_METRICS:
            out["metrics"][name] = {"error": f"unknown metric; choose from {sorted(TREND_METRICS)}"}
            continue
        table, col, higher_better = TREND_METRICS[name]

        def vals(a: date, b: date) -> list[float]:
            q = f"SELECT {col} v FROM {table} WHERE day BETWEEN ? AND ? AND {col} IS NOT NULL"  # noqa: B023
            return [r["v"] for r in conn.execute(q, (a.isoformat(), b.isoformat()))]

        rv, bv = vals(r_start, e), vals(b_start, b_end)
        scale = 3600 if col == "total_s" else 60 if col in ("deep_s", "rem_s") else 1
        if not rv and not bv:
            continue
        m: dict[str, Any] = {"recent_n": len(rv), "baseline_n": len(bv)}
        if col in ("total_s",):
            m["unit"] = "hours"
        elif col in ("deep_s", "rem_s"):
            m["unit"] = "minutes"
        if rv:
            m["recent_avg"] = round(mean(rv) / scale, 2)
        if bv:
            m["baseline_avg"] = round(mean(bv) / scale, 2)
            if len(bv) > 1:
                m["baseline_sd"] = round(pstdev(bv) / scale, 2)
        if rv and bv:
            diff = m["recent_avg"] - m["baseline_avg"]
            m["change"] = round(diff, 2)
            if m["baseline_avg"]:
                m["change_pct"] = round(100 * diff / m["baseline_avg"], 1)
            sd = m.get("baseline_sd")
            if sd:
                m["z"] = round(diff / sd, 2)
            if higher_better is not None and abs(m.get("z", 0)) >= 1:
                m["direction"] = "better" if (diff > 0) == higher_better else "worse"
        out["metrics"][name] = m
    # Garmin's own personal HRV baseline for the most recent night we have.
    hb = conn.execute(
        "SELECT day, baseline_low_upper, baseline_balanced_low, baseline_balanced_upper, weekly_avg, status "
        "FROM hrv WHERE day <= ? ORDER BY day DESC LIMIT 1",
        (e.isoformat(),),
    ).fetchone()
    if hb:
        out["garmin_hrv_baseline"] = {k: v for k, v in dict(hb).items() if v is not None}
    return out


def sync_status(conn: sqlite3.Connection | None) -> dict[str, Any]:
    if conn is None:
        return {}
    last = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
    last_ok = conn.execute("SELECT finished_at FROM sync_runs WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
    span = conn.execute("SELECT MIN(day) a, MAX(day) b, COUNT(*) n FROM daily").fetchone()
    return {
        "last_run": dict(last) if last else None,
        "last_ok_at": last_ok[0] if last_ok else None,
        "days_stored": span["n"],
        "first_day": span["a"],
        "last_day": span["b"],
        "activities": conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0],
    }


def connect_ro(path, p=None) -> sqlite3.Connection | None:
    """Read-only DB for the MCP server and the read commands. Works on a read-only mount too
    (uses the snapshot the sync keeps next to the DB)."""
    from .config import paths

    p = p or paths()
    if not path.exists() and not p.snapshot.exists():
        return None
    try:
        return db.connect_readonly(path, p.snapshot, p.writable())
    except sqlite3.Error:
        return None
