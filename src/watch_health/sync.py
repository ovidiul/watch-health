"""Pull the last N days from Garmin Connect into SQLite."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)

from . import db
from .auth import NotLoggedIn, client_from_tokens
from .config import Paths, atomic_write_text, paths, today

log = logging.getLogger("watch_health.sync")

MAX_DAYS = 3650
# After a 429, skip scheduled runs for 1 h, then 2, 4, 8, at most 12 h. Reset by a good run.
BACKOFF_BASE_S = 3600
BACKOFF_MAX_S = 12 * 3600

# endpoint name -> how to call it for one day
DAY_ENDPOINTS: dict[str, Callable[[Any, str], Any]] = {
    "user_summary": lambda g, d: g.get_user_summary(d),
    "sleep": lambda g, d: g.get_sleep_data(d),
    "hrv": lambda g, d: g.get_hrv_data(d),
    "body_battery": lambda g, d: g.get_body_battery(d),
    "stress": lambda g, d: g.get_stress_data(d),
    "training_readiness": lambda g, d: g.get_training_readiness(d),
    "training_status": lambda g, d: g.get_training_status(d),
    "max_metrics": lambda g, d: g.get_max_metrics(d),
    "spo2": lambda g, d: g.get_spo2_data(d),
    "respiration": lambda g, d: g.get_respiration_data(d),
}


def day_range(days: int, end: date | None = None) -> list[str]:
    """``days`` calendar days ending ``end`` (default: today in the user's time zone)."""
    end = end or today()
    return [(end - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


def default_pause(days: int) -> float:
    """Seconds between API calls: brisk for the hourly few-day sync, gentle for backfills."""
    return 0.3 if days <= 7 else 1.0


def _mirror_to_influx(conn, start: str, end: str) -> None:
    from . import influx

    try:
        influx.write(conn, start, end)
    except Exception as e:  # Influx down must not fail the sync; SQLite is the source of truth
        log.warning("influx mirror failed: %s", str(e)[:200])


def _snapshot(conn, p: Paths) -> None:
    try:
        db.write_snapshot(conn, p.snapshot)
    except Exception as e:  # the snapshot is a convenience for read-only readers; never fail the sync
        log.warning("snapshot failed: %s", type(e).__name__)


def read_state(p: Paths) -> dict[str, Any]:
    try:
        data = json.loads(p.state_file.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(p: Paths, **state: Any) -> None:
    atomic_write_text(p.state_file, json.dumps({"at": db.now_iso(), **state}, indent=1))


def backoff_remaining(p: Paths, now: float | None = None) -> float:
    """Seconds left before the next run may call Garmin after a 429 (0 = go ahead)."""
    until = read_state(p).get("retry_after_epoch")
    now = time.time() if now is None else now
    return max(0.0, float(until) - now) if isinstance(until, (int, float)) else 0.0


def _result(p: Paths, status: str, message: str, **extra: Any) -> dict[str, Any]:
    write_state(p, status=status, message=message, **extra)
    return {"status": status, "message": message, **extra}


def sync(
    days: int = 3,
    p: Paths | None = None,
    pause: float | None = None,
    garmin: Any = None,
    progress: Callable[[int, int, str], None] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Fetch ``days`` days ending today (user's time zone). Returns a summary dict and records it
    in sync_state.json. Never raises for expected states: not logged in, tokens rejected,
    rate-limited, backing off, or a demo database."""
    p = p or paths()
    p.ensure()
    if not 1 <= days <= MAX_DAYS:
        raise ValueError(f"--days must be between 1 and {MAX_DAYS}")
    pause = default_pause(days) if pause is None else pause
    started = db.now_iso()
    span = day_range(days)
    prev = read_state(p)

    wait = backoff_remaining(p)
    if wait > 0 and not force:
        msg = f"Garmin rate-limited an earlier run; backing off for {wait / 60:.0f} more min (use --force to override)"
        log.info(msg)
        return {"status": "backing_off", "message": msg}

    conn = db.connect(p.db) if p.db.exists() else None
    try:
        from .demo import is_demo

        if conn is not None and is_demo(conn):
            msg = (
                "this database holds demo data; run `watch-health demo-data --wipe` before syncing real data "
                "(or point WATCH_HEALTH_HOME at another directory)"
            )
            log.warning(msg)
            return _result(p, "demo_data", msg)
    finally:
        if conn is not None:
            conn.close()

    if garmin is None:
        try:
            garmin = client_from_tokens(p)
        except NotLoggedIn:
            log.info("not logged in yet; nothing to do")
            return _result(p, "not_logged_in", "run `watch-health login` first")
        except GarminConnectAuthenticationError as e:
            log.warning("saved tokens were rejected; log in again (%s)", type(e).__name__)
            return _result(p, "auth_failed", "saved tokens were rejected; run `watch-health login` again")
        except GarminConnectTooManyRequestsError:
            return _rate_limited(p, prev, span)
        except Exception as e:  # unreadable token file, network down, Garmin outage, library change
            msg = f"could not load the saved login ({type(e).__name__}); will retry next run"
            log.warning(msg)
            return _result(p, "error", msg)

    conn = db.connect(p.db)
    fetched = errors = 0
    status = "ok"
    message = ""
    try:
        for i, d in enumerate(span, 1):
            if progress:
                progress(i, len(span), d)
            for name, call in DAY_ENDPOINTS.items():
                try:
                    if db.store_raw(conn, name, d, call(garmin, d)):
                        fetched += 1
                except (GarminConnectTooManyRequestsError, GarminConnectAuthenticationError):
                    raise
                except Exception as e:  # one endpoint failing must not stop the rest
                    errors += 1
                    log.warning("%s %s failed: %s", name, d, type(e).__name__)
                time.sleep(pause)
            conn.commit()
        try:
            acts = garmin.get_activities_by_date(span[0], span[-1]) or []
            for a in acts:
                if db.store_raw(
                    conn, "activity", str(a.get("activityId")), a, day=str(a.get("startTimeLocal", ""))[:10]
                ):
                    fetched += 1
            conn.commit()
        except (GarminConnectTooManyRequestsError, GarminConnectAuthenticationError):
            raise
        except Exception as e:
            errors += 1
            log.warning("activities failed: %s", type(e).__name__)
        _mirror_to_influx(conn, span[0], span[-1])
        _snapshot(conn, p)
    except GarminConnectTooManyRequestsError:
        status, message = "rate_limited", "Garmin rate-limited us"
    except GarminConnectAuthenticationError:
        status, message = "auth_failed", "tokens rejected; run `watch-health login` again"
        log.warning(message)
    finally:
        conn.commit()
        conn.execute(
            "INSERT INTO sync_runs (started_at, finished_at, status, days_from, days_to, fetched, errors, message)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (started, db.now_iso(), status, span[0], span[-1], fetched, errors, message),
        )
        conn.commit()
        conn.close()

    if status == "rate_limited":
        return _rate_limited(p, prev, span, fetched=fetched, errors=errors)
    summary = {"status": status, "from": span[0], "to": span[-1], "fetched": fetched, "errors": errors}
    write_state(p, **summary, message=message)
    log.info("sync %s", summary)
    return summary


def _rate_limited(p: Paths, prev: dict[str, Any], span: list[str], **extra: Any) -> dict[str, Any]:
    strikes = int(prev.get("rate_limit_strikes") or 0) + 1 if prev.get("status") == "rate_limited" else 1
    delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** (strikes - 1))
    until = time.time() + delay
    when = datetime.fromtimestamp(until, UTC).isoformat(timespec="minutes")
    msg = f"Garmin rate-limited us; no calls until {when} (strike {strikes})"
    log.warning(msg)
    return _result(
        p,
        "rate_limited",
        msg,
        rate_limit_strikes=strikes,
        retry_after_epoch=round(until),
        **{"from": span[0], "to": span[-1]},
        **extra,
    )
