"""Read commands: ask your data from any terminal, script or AI agent.

All of them read the local SQLite database only (no network, no writes) and print JSON by
default (``--format table`` for people). They share one implementation with the MCP server
(``api.py``). Exit codes: 0 ok, 2 bad input, 3 no data yet, 1 anything else.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from collections.abc import Callable
from typing import Any

from . import api
from . import queries as q
from .config import paths

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_NO_DATA = 0, 1, 2, 3

# Commands the restricted `agent` entrypoint (SSH forced command) may run.
AGENT_COMMANDS = (*api.VIEWS, "status", "mcp")

EPILOG = """\
Output: JSON on stdout (schema "watch-health.<command>/1"; see AGENTS.md), or --format table.
Errors: JSON {"schema": "watch-health.error/1", "error": ..., "code": ...} on stdout, plus a
non-zero exit code: 2 bad input, 3 no data yet (log in and sync first), 1 other.
Dates are YYYY-MM-DD in your time zone (WATCH_HEALTH_TZ). Read-only: never contacts Garmin."""


class ReadError(Exception):
    def __init__(self, message: str, code: str, exit_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


# --------------------------------------------------------------------------- output


def emit(obj: dict[str, Any], fmt: str) -> None:
    if fmt == "table":
        sys.stdout.write(render_table(obj) + "\n")
    else:
        sys.stdout.write(json.dumps(obj, indent=1, ensure_ascii=False) + "\n")


def _flat(d: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        elif isinstance(v, list):
            out[key] = f"[{len(v)} items]"
        else:
            out[key] = v
    return out


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.2f}".rstrip("0").rstrip(".")
    return str(v)


FIRST = (
    "day",
    "name",
    "type",
    "score",
    "hours",
    "minutes",
    "km",
    "pace_per_km",
    "avg_hr",
    "training_load",
    "last_night_avg",
    "weekly_avg",
    "status",
    "sleep.score",
    "sleep.hours",
    "hrv.last_night_avg",
)
HIDE_SUFFIX = ("_s", "_id", "_gmt", "_ms")


def _grid(rows: list[dict[str, Any]], max_cols: int = 12) -> str:
    flat = [_flat(r) for r in rows]
    seen: list[str] = []
    for r in flat:
        for k in r:
            if k not in seen and not k.endswith(HIDE_SUFFIX):
                seen.append(k)
    cols = [c for c in FIRST if c in seen] + [c for c in seen if c not in FIRST]
    cols = cols[:max_cols]
    cells = [[_cell(r.get(c)) for c in cols] for r in flat]
    widths = [max([len(c)] + [len(row[i]) for row in cells]) for i, c in enumerate(cols)]
    line = "  ".join(c.ljust(w) for c, w in zip(cols, widths, strict=True))
    body = ["  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)) for row in cells]
    return "\n".join([line, "  ".join("-" * w for w in widths), *body])


def render_table(obj: dict[str, Any]) -> str:
    """Readable, not parseable: lists become column tables, dicts become key: value lines."""
    head = {k: v for k, v in obj.items() if k not in ("schema", "generated_at") and not isinstance(v, (list, dict))}
    parts = ["  ".join(f"{k}: {_cell(v)}" for k, v in head.items())]
    for k, v in obj.items():
        if isinstance(v, list):
            parts.append(f"\n{k} ({len(v)})")
            parts.append(_grid(v) if v and isinstance(v[0], dict) else "  " + ", ".join(map(_cell, v)))
        elif isinstance(v, dict):
            parts.append(f"\n{k}")
            for kk, vv in v.items():
                if isinstance(vv, list) and vv and isinstance(vv[0], dict):
                    parts.append(f"  {kk}:")
                    parts.append(_grid(vv))
                else:
                    flat = _flat(vv) if isinstance(vv, dict) else {"": vv}
                    vals = "  ".join(f"{fk}={_cell(fv)}" if fk else _cell(fv) for fk, fv in flat.items())
                    parts.append(f"  {kk}: {vals}")
    return "\n".join(parts)


# --------------------------------------------------------------------------- commands


def _conn():
    p = paths()
    conn = q.connect_ro(p.db, p)
    if conn is None:
        raise ReadError(
            "no data yet: run `watch-health login` (then it syncs), or `watch-health demo-data` to try it",
            "no_data",
            EXIT_NO_DATA,
        )
    return conn


def _range(a: argparse.Namespace, default: int) -> tuple[str, str]:
    try:
        return api.days_range(a.days, a.start, a.end, default)
    except q.BadDate as e:
        msg = str(e).replace("start_date", "--start").replace("end_date", "--end")
        raise ReadError(msg, "bad_input", EXIT_USAGE) from None


def _with(fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    conn = _conn()
    try:
        return fn(conn)
    finally:
        conn.close()


def run_view(a: argparse.Namespace) -> dict[str, Any]:
    v = a.view
    if v == "today":
        return _with(lambda c: api.envelope("today", **api.today_view(c)))
    if v == "context":
        days = max(1, min(a.days or 7, 60))
        return _with(lambda c: api.envelope("context", **api.context(c, days)))
    if v == "compare":
        metrics = [m.strip() for m in a.metrics.split(",")] if a.metrics else None
        try:
            if a.end:
                q.parse_day(a.end, "--end")
        except q.BadDate as e:
            raise ReadError(str(e), "bad_input", EXIT_USAGE) from None
        return _with(lambda c: api.envelope("compare", **api.compare(c, metrics, a.recent, a.baseline, a.end)))
    defaults = {"summary": 7, "sleep": 7, "hrv": 14, "body-battery": 7, "readiness": 7, "activities": 30}
    s, e = _range(a, defaults[v])

    def body(c) -> dict[str, Any]:
        if v == "summary":
            items = api.summary(c, s, e)
        elif v == "sleep":
            items = api.sleep(c, s, e)
        elif v == "hrv":
            items = api.hrv(c, s, e)
        elif v == "body-battery":
            items = api.body_battery(c, s, e, a.samples)
        elif v == "readiness":
            items = api.readiness(c, s, e)
        else:
            items = api.activities(c, s, e, a.type, a.limit)
        return api.envelope(v, **{"from": s, "to": e, "items": items})

    return _with(body)


def cmd_view(a: argparse.Namespace) -> int:
    try:
        emit(run_view(a), a.format)
        return EXIT_OK
    except ReadError as e:
        return fail(str(e), e.code, e.exit_code, a.format)
    except Exception as e:  # noqa: BLE001  agents get JSON, not a traceback
        return fail(f"unexpected error: {type(e).__name__}: {str(e)[:200]}", "error", EXIT_ERROR, a.format)


def fail(message: str, code: str, exit_code: int, fmt: str = "json") -> int:
    if fmt == "table":
        print(f"watch-health: {message}", file=sys.stderr)
    else:
        sys.stdout.write(json.dumps({"schema": "watch-health.error/1", "error": message, "code": code}) + "\n")
    return exit_code


HELP = {
    "today": ("Last night's sleep and HRV, today's numbers so far, latest workout.", None),
    "summary": ("One merged record per day: sleep, HRV, resting HR, Body Battery, stress, steps…", 7),
    "sleep": ("Sleep per night (day = the morning you woke): score, stages, start/end.", 7),
    "hrv": ("Overnight HRV with Garmin's personal baseline band and status.", 14),
    "body-battery": ("Body Battery per day (high, low, charged, drained, at wake).", 7),
    "readiness": ("Garmin training readiness, on watches that have it.", 7),
    "activities": ("Workouts, newest first: type, name, minutes, km, pace, HR, load.", 30),
    "compare": ("Recent days vs your own baseline: change, percent, z-score, better or worse.", None),
    "context": ("Compact multi-metric snapshot for an AI agent (today + N days + compare + workouts).", None),
}


def add_read_commands(sub: argparse._SubParsersAction) -> None:
    for name, (text, default_days) in HELP.items():
        s = sub.add_parser(
            name,
            help=text,
            description=text + "\n\n" + EPILOG,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        s.add_argument("--format", choices=("json", "table"), default="json", help="default: json")
        if default_days is not None:
            s.add_argument("--days", type=int, default=None, help=f"last N days, ending today (default {default_days})")
            s.add_argument("--start", help="first day, YYYY-MM-DD")
            s.add_argument("--end", help="last day, YYYY-MM-DD (default today)")
        if name == "body-battery":
            s.add_argument("--samples", action="store_true", help="add a thinned [epoch_ms, level] series per day")
        if name == "activities":
            s.add_argument("--type", help="filter by type substring, e.g. running, strength")
            s.add_argument("--limit", type=int, default=50, help="at most this many (default 50, max 500)")
        if name == "compare":
            s.add_argument("--recent", type=int, default=7, help="recent window in days (default 7, ending yesterday)")
            s.add_argument("--baseline", type=int, default=28, help="baseline window just before it (default 28)")
            s.add_argument("--metrics", help="comma-separated, default all: " + ",".join(q.TREND_METRICS))
            s.add_argument("--end", help="last day of the recent window (default yesterday)")
        if name == "context":
            s.add_argument("--days", type=int, default=None, help="days of daily detail (default 7)")
        s.set_defaults(func=cmd_view, view=name, log="read")


# --------------------------------------------------------------------------- agent entrypoint


def agent_argv(argv: list[str]) -> list[str] | None:
    """The command an `agent` call may run, or None if it isn't allowed. Takes argv, or the SSH
    forced-command's $SSH_ORIGINAL_COMMAND when argv is empty. Raises ReadError on bad quoting."""
    if not argv:
        try:
            argv = shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
        except ValueError as e:
            raise ReadError(f"bad command quoting: {e}", "bad_input", EXIT_USAGE) from None
    if argv and os.path.basename(argv[0]) == "watch-health":
        argv = argv[1:]
    if not argv or argv[0] in ("-h", "--help", "help"):
        return []
    return argv if argv[0] in AGENT_COMMANDS else None


def agent_help() -> str:
    lines = ["watch-health agent: read-only entrypoint (for SSH forced commands and sandboxed agents).", ""]
    lines += [f"  {n:<13} {HELP[n][0]}" for n in api.VIEWS]
    lines += [
        f"  {'status':<13} Login state, last sync, time zone, row counts.",
        f"  {'mcp':<13} The read-only MCP server on stdio.",
        "",
        EPILOG,
    ]
    return "\n".join(lines)
