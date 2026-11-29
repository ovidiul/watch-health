"""Synthetic demo data: try the dashboard and the MCP tools without a Garmin account.

``garmin-health demo-data`` fills an EMPTY database with made-up, plausible numbers and
marks it as demo data (``meta.demo``). Real syncs refuse to write into a demo database, so
fake and real numbers never mix. ``garmin-health demo-data --wipe`` removes it again.

The numbers belong to nobody. They follow a generic pattern: a steady stretch, a few
hard training weeks, then a short, poorer-sleep patch.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from . import db
from .config import today

DEMO_KEY = "demo"
TIDY_TABLES = ("daily", "sleep", "hrv", "readiness", "activities")


class RealDataPresent(Exception):
    pass


def is_demo(conn: sqlite3.Connection) -> bool:
    return db.get_meta(conn, DEMO_KEY) is not None


def series(days: int = 60, end: date | None = None, seed: int = 2024) -> list[dict[str, Any]]:
    """One dict per day, oldest first. Pure: no DB, deterministic for a given seed."""
    rnd = random.Random(seed)  # noqa: S311  demo data, not crypto
    end = end or today()
    out: list[dict[str, Any]] = []
    hrv_hist: list[float] = []
    for i in range(days):
        d = end - timedelta(days=days - 1 - i)
        frac = i / max(1, days - 1)  # 0 .. 1 across the period
        hard = 0.45 <= frac <= 0.6  # a block of harder training
        rough = frac >= 0.8  # the last fifth: shorter, later nights
        hrv = 66 - (7 if rough else 0) - (3 if hard else 0) + rnd.gauss(0, 4)
        hrv_hist.append(hrv)
        weekly = sum(hrv_hist[-7:]) / len(hrv_hist[-7:])
        sleep_h = (6.9 if rough else 7.6) + rnd.gauss(0, 0.4)
        score = round((78 if rough else 84) + rnd.gauss(0, 4))
        bedtime_min = (23 * 60 + 50 if rough else 22 * 60 + 50) + rnd.gauss(0, 25)
        acwr = (1.45 if hard else 1.05) + rnd.gauss(0, 0.07)
        deep = sleep_h * (0.16 + rnd.gauss(0, 0.02))
        rem = sleep_h * (0.21 + rnd.gauss(0, 0.02))
        awake = 0.25 + abs(rnd.gauss(0, 0.1))
        light = max(0.5, sleep_h - deep - rem)
        start = datetime.combine(d - timedelta(days=1), datetime.min.time()) + timedelta(minutes=bedtime_min)
        readiness = max(5, min(100, round(72 - (18 if rough else 0) - (12 if hard else 0) + rnd.gauss(0, 8))))
        out.append(
            {
                "day": d.isoformat(),
                "hrv": round(hrv),
                "hrv_weekly": round(weekly),
                "hrv_low": 58,
                "hrv_high": 76,
                "hrv_status": "UNBALANCED" if weekly < 58 else "BALANCED",
                "sleep_h": round(sleep_h, 2),
                "deep_h": deep,
                "rem_h": rem,
                "light_h": light,
                "awake_h": awake,
                "sleep_score": score,
                "sleep_start": start,
                "sleep_end": start + timedelta(hours=sleep_h + awake),
                "resting_hr": round(54 + (2 if rough else 0) + rnd.gauss(0, 1.2)),
                "bb_at_wake": max(20, min(100, round((60 if rough else 76) + rnd.gauss(0, 7)))),
                "stress": max(10, min(60, round((33 if rough else 27) + rnd.gauss(0, 4)))),
                "steps": max(1500, round(rnd.gauss(8800, 2600))),
                "acwr": round(acwr, 2),
                "training_status": "STRAINED" if hard else "PRODUCTIVE",
                "vo2max": 44.0,
                "readiness": readiness,
            }
        )
    return out


WORKOUTS = [  # (type, name, minutes, km, avg HR, load, aerobic TE)
    ("running", "Easy Run", 42, 7.2, 138, 70, 2.6),
    ("strength_training", "Strength", 35, 0.0, 112, 35, 1.4),
    ("running", "Intervals", 50, 9.0, 156, 160, 3.8),
    ("cycling", "Bike Commute", 30, 11.5, 121, 30, 1.5),
    ("running", "Long Run", 95, 17.5, 145, 210, 4.1),
]


def _activities(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    for i, r in enumerate(rows):
        if i % 2:  # every other day
            continue
        kind, name, minutes, km, hr, load, te = WORKOUTS[(i // 2) % len(WORKOUTS)]
        start = datetime.fromisoformat(r["day"]).replace(hour=7, minute=30)
        db.upsert(
            conn,
            "activities",
            {
                "activity_id": 9_000_000_000 + i,
                "day": r["day"],
                "start_local": start.isoformat(sep=" "),
                "start_gmt": start.isoformat(sep=" "),
                "name": name,
                "type": kind,
                "duration_s": minutes * 60,
                "distance_m": km * 1000,
                "avg_hr": hr,
                "training_load": load,
                "aerobic_te": te,
                "avg_speed_mps": (km * 1000 / (minutes * 60)) if km else None,
            },
        )


def _secs(h: float) -> int:
    return int(h * 3600)


def write(conn: sqlite3.Connection, days: int = 60, end: date | None = None) -> int:
    has_real = conn.execute("SELECT COUNT(*) FROM raw").fetchone()[0]
    if has_real:
        raise RealDataPresent("this DB already holds synced Garmin data; demo data is only for an empty DB")
    if not is_demo(conn) and any(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in TIDY_TABLES):
        raise RealDataPresent("this DB is not empty; demo data is only for an empty DB")
    rows = series(days, end)
    for r in rows:
        d = r["day"]
        db.upsert(
            conn,
            "daily",
            {
                "day": d,
                "steps": r["steps"],
                "step_goal": 8000,
                "resting_hr": r["resting_hr"],
                "avg_stress": r["stress"],
                "max_stress": min(99, r["stress"] + 55),
                "bb_at_wake": r["bb_at_wake"],
                "bb_high": r["bb_at_wake"],
                "bb_low": max(5, r["bb_at_wake"] - 55),
                "bb_charged": 50,
                "bb_drained": 55,
                "vo2max": r["vo2max"],
                "training_status": r["training_status"],
                "acwr": r["acwr"],
                "acute_load": round(350 * r["acwr"]),
                "chronic_load": 350,
                "spo2_avg": 96,
                "resp_waking_avg": 15,
            },
        )
        db.upsert(
            conn,
            "sleep",
            {
                "day": d,
                "score": r["sleep_score"],
                "total_s": _secs(r["sleep_h"]),
                "deep_s": _secs(r["deep_h"]),
                "light_s": _secs(r["light_h"]),
                "rem_s": _secs(r["rem_h"]),
                "awake_s": _secs(r["awake_h"]),
                "sleep_start_local": r["sleep_start"].isoformat(timespec="seconds"),
                "sleep_end_local": r["sleep_end"].isoformat(timespec="seconds"),
                "resting_hr": r["resting_hr"],
            },
        )
        db.upsert(
            conn,
            "hrv",
            {
                "day": d,
                "last_night_avg": r["hrv"],
                "weekly_avg": r["hrv_weekly"],
                "baseline_balanced_low": r["hrv_low"],
                "baseline_balanced_upper": r["hrv_high"],
                "baseline_low_upper": r["hrv_low"] - 5,
                "status": r["hrv_status"],
            },
        )
        db.upsert(
            conn,
            "readiness",
            {"day": d, "score": r["readiness"], "level": "LOW" if r["readiness"] < 50 else "MODERATE"},
        )
    _activities(conn, rows)
    db.set_meta(conn, DEMO_KEY, f"{rows[0]['day']}..{rows[-1]['day']}")
    conn.execute(
        "INSERT INTO sync_runs (started_at, finished_at, status, days_from, days_to, fetched, errors, message)"
        " VALUES (?, ?, 'ok', ?, ?, ?, 0, 'demo data')",
        (db.now_iso(), db.now_iso(), rows[0]["day"], rows[-1]["day"], len(rows)),
    )
    conn.commit()
    return len(rows)


def wipe(conn: sqlite3.Connection) -> bool:
    """Delete demo data. Refuses (returns False) when the DB isn't a demo DB."""
    if not is_demo(conn):
        return False
    for t in (*TIDY_TABLES, "sync_runs"):
        conn.execute(f"DELETE FROM {t}")
    db.set_meta(conn, DEMO_KEY, None)
    conn.commit()
    return True
