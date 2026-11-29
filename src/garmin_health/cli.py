"""garmin-health: Garmin Connect -> local SQLite (+ optional InfluxDB) -> MCP for Claude."""

from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import logging
import logging.handlers
import os
import random
import sys
import time
from contextlib import contextmanager

from . import __version__, db
from .config import is_logged_in, load_config_file, paths, setting

MFA_TRIES = 3


def setup_logging(name: str, verbose: bool = False) -> None:
    """Log to logs/<name>.log and to stderr (so `docker logs` and journald see it). Set
    GARMIN_LOG_STDERR=0 to keep stderr quiet, e.g. under cron. The MCP server only sends
    warnings to stderr: stdout carries the protocol and clients show stderr as noise."""
    p = paths()
    p.ensure()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handler = logging.handlers.RotatingFileHandler(p.logs / f"{name}.log", maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(fmt)
    handlers: list[logging.Handler] = [handler]
    if setting("GARMIN_LOG_STDERR", "1") != "0" or verbose:
        err = logging.StreamHandler(sys.stderr)
        err.setFormatter(fmt)
        if name == "mcp" and not verbose:
            err.setLevel(logging.WARNING)
        handlers.append(err)
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers, force=True)
    # Library debug output can include request details; keep it out of our logs.
    for noisy in ("garminconnect", "urllib3", "curl_cffi", "requests", "httpx", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@contextmanager
def single_instance(name: str):
    p = paths()
    p.ensure()
    fh = open(p.home / f".{name}.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logging.getLogger("garmin_health").info("%s already running; skipping", name)
        fh.close()
        yield False
        return
    try:
        yield True
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def days_arg(value: str) -> int:
    from .sync import MAX_DAYS

    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not 1 <= n <= MAX_DAYS:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_DAYS}")
    return n


# --------------------------------------------------------------------------- login


def cmd_login(args: argparse.Namespace) -> int:
    """Terminal login. Shares the failure backoff with the web page, so neither can hammer
    Garmin into locking the account; up to 3 MFA codes on the same pending login."""
    from .auth import PendingLogin
    from .web_login import Backoff, describe_error, friendly_error, hhmm

    p = paths()
    backoff = Backoff(p.home / "login_failures.json")
    wait = backoff.wait_seconds()
    if wait > 0:
        print(
            "Too many failed sign-ins recently. To avoid locking your Garmin account, "
            f"try again at {hhmm(time.time() + wait)}."
        )
        return 1
    try:
        email = args.email or input("Garmin email: ").strip()
        password = getpass.getpass("Garmin password (used once, never stored): ")
    except (EOFError, KeyboardInterrupt):
        print("\ncancelled")
        return 130
    if not email or not password:
        print("Email and password are both needed.")
        return 1
    pending = PendingLogin(p)
    try:
        needs_mfa = pending.start(email, password)
    except Exception as e:  # noqa: BLE001
        backoff.record_failure()
        logging.getLogger("garmin_health").warning("login failed: %s", describe_error(e, email, password))
        print(friendly_error(e))
        print(f"Details: {describe_error(e, email, password)}")
        return 1
    finally:
        password = ""  # noqa: F841
    if needs_mfa:
        where = {"sms": "by text message", "totp": "in your authenticator app", "app": "in your authenticator app"}
        how = where.get((pending.mfa_method or "").lower(), "by email")
        print(f"Password accepted. Garmin sent a verification code {how}.")
        for attempt in range(1, MFA_TRIES + 1):
            try:
                code = "".join(ch for ch in input("Verification code: ") if ch.isdigit())
            except (EOFError, KeyboardInterrupt):
                print("\ncancelled")
                pending.discard()
                return 130
            try:
                pending.finish(code)
                break
            except Exception as e:  # noqa: BLE001  wrong code: the pending login stays usable
                left = MFA_TRIES - attempt
                logging.getLogger("garmin_health").warning(
                    "MFA code attempt %d failed: %s", attempt, describe_error(e, code)
                )
                if left:
                    tries = "try" if left == 1 else "tries"
                    print(f"Garmin didn't accept that code. Use the newest message; {left} {tries} left.")
                else:
                    pending.discard()
                    backoff.record_failure()
                    print(
                        "Garmin rejected the code 3 times, so this login was cancelled. "
                        "Run `garmin-health login` again for a new code."
                    )
                    return 1
    backoff.reset()
    print(f"Logged in. Tokens saved in {p.tokens_dir} (0600). Your password was not stored.")
    if not args.no_sync:
        return cmd_sync(argparse.Namespace(days=args.days, pause=None, force=False))
    return 0


def cmd_login_web(args: argparse.Namespace) -> int:
    from . import web_login

    def first_sync(progress):
        from .sync import sync

        with single_instance("sync") as ok:
            if not ok:  # the hourly timer got there first; it will finish the job
                return {"status": "ok", "note": "hourly sync already running"}
            return sync(days=args.days, progress=progress)

    try:
        return web_login.serve(host=args.host, port=args.port, hours=args.hours, sync_fn=first_sync)
    except ValueError as e:
        print(f"garmin-health login-web: {e}", file=sys.stderr)
        return 2


# --------------------------------------------------------------------------- sync


def _previous_status() -> str | None:
    try:
        return json.loads(paths().state_file.read_text()).get("status")
    except (OSError, ValueError, AttributeError):
        return None


def _notify_transition(before: str | None, after: str | None) -> None:
    """Push once when the login stops working, and once when it works again."""
    from . import notify

    if after == "auth_failed" and before != "auth_failed":
        notify.send(
            "Garmin login expired",
            "Saved Garmin tokens were rejected. Run `garmin-health login` (or open the login page) to reconnect.",
            "high",
        )
    elif after == "ok" and before == "auth_failed":
        notify.send("Garmin sync is back", "Garmin data is syncing again.")


def run_sync_once(days: int, pause: float | None, force: bool = False) -> dict | None:
    from .sync import sync

    if not is_logged_in():
        logging.getLogger("garmin_health").info("not logged in yet; skipping sync (run `garmin-health login`)")
        return None
    with single_instance("sync") as ok:
        if not ok:
            return None
        before = _previous_status()
        result = sync(days=days, pause=pause, force=force)
    _notify_transition(before, result.get("status"))
    return result


def cmd_sync(args: argparse.Namespace) -> int:
    result = run_sync_once(args.days, args.pause, getattr(args, "force", False))
    if result is None:
        return 0
    print(json.dumps(result))
    if result.get("status") in ("demo_data", "auth_failed"):
        print(f"garmin-health sync: {result.get('message')}", file=sys.stderr)
        return 1
    return 0


def cmd_daemon(args: argparse.Namespace) -> int:
    """Sync now, then every --every minutes (with a little jitter). For containers and for
    machines without cron/systemd/launchd. Ctrl-C to stop."""
    log = logging.getLogger("garmin_health")
    log.info("daemon: syncing every %d min", args.every)
    while True:
        try:
            run_sync_once(args.days, args.pause)
        except Exception as e:  # noqa: BLE001  keep the loop alive; the next run retries
            log.warning("sync crashed: %s", type(e).__name__)
        time.sleep(max(60, args.every * 60 + random.uniform(-60, 60)))  # noqa: S311  jitter, not crypto


# --------------------------------------------------------------------------- other


def cmd_status(args: argparse.Namespace) -> int:
    from .config import local_tz, today

    p = paths()
    out: dict = {
        "home": str(p.home),
        "logged_in": is_logged_in(p),
        "db": str(p.db),
        "today": today().isoformat(),
        "timezone": str(local_tz()),
    }
    if p.state_file.exists():
        out["last_sync"] = json.loads(p.state_file.read_text())
    if p.db.exists():
        conn = db.connect(p.db, readonly=True)
        out["schema_version"] = conn.execute("PRAGMA user_version").fetchone()[0]
        out["demo_data"] = db.get_meta(conn, "demo")
        out["rows"] = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in db.PRIMARY_KEYS}
        out["latest_day"] = conn.execute("SELECT MAX(day) FROM daily").fetchone()[0]
    print(json.dumps(out, indent=1))
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import main as mcp_main

    mcp_main()  # stdio; stdout carries the protocol
    return 0


def cmd_influx_backfill(args: argparse.Namespace) -> int:
    from . import influx

    if not influx.load_config():
        print(
            "InfluxDB isn't configured: set INFLUX_URL, INFLUX_ORG, INFLUX_BUCKET and INFLUX_TOKEN (see .env.example)"
        )
        return 1
    conn = db.connect(paths().db)
    span = conn.execute(
        "SELECT MIN(day), MAX(day) FROM (SELECT day FROM daily UNION SELECT day FROM sleep "
        "UNION SELECT day FROM activities)"
    ).fetchone()
    if not span[0]:
        print("no data yet")
        return 0
    print(f"wrote {influx.write(conn, span[0], span[1])} points for {span[0]}..{span[1]}")
    return 0


def cmd_demo_data(args: argparse.Namespace) -> int:
    from datetime import date

    from . import demo, influx

    conn = db.connect(paths().db)
    if args.wipe:
        span = db.get_meta(conn, demo.DEMO_KEY)
        if not demo.wipe(conn):
            print("this database has no demo data; nothing removed")
            return 1
        print(f"removed demo data from {paths().db}")
        if span and influx.load_config():
            start, _, end = span.partition("..")
            influx.delete_range(start, end)
            print(f"influx: removed demo points for {start}..{end}")
        return 0
    try:
        end = date.fromisoformat(args.end) if args.end else None
        n = demo.write(conn, days=args.days, end=end)
    except ValueError as e:
        print(f"bad --end: {e}")
        return 2
    except demo.RealDataPresent as e:
        print(f"not writing demo data: {e}")
        return 1
    print(f"wrote {n} days of synthetic demo data to {paths().db}")
    print("Real syncs refuse to run on this DB until you remove it: garmin-health demo-data --wipe")
    if influx.load_config():
        span = conn.execute("SELECT MIN(day), MAX(day) FROM daily").fetchone()
        print(f"influx: wrote {influx.write(conn, span[0], span[1])} points")
    return 0


def cmd_reparse(args: argparse.Namespace) -> int:
    conn = db.connect(paths().db)
    print(f"re-applied {db.reparse_all(conn)} rows")
    return 0


def main(argv: list[str] | None = None) -> None:
    os.umask(0o077)  # logs, state, locks and the DB are private to this user
    load_config_file()
    ap = argparse.ArgumentParser(prog="garmin-health", description=__doc__)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version=f"garmin-health {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="log in from this terminal (MFA supported)")
    s.add_argument("--email")
    s.add_argument("--days", type=days_arg, default=3, help="days to sync after login")
    s.add_argument("--no-sync", action="store_true")
    s.set_defaults(func=cmd_login, log="login")

    s = sub.add_parser("login-web", help="one-time local login page (127.0.0.1 by default)")
    s.add_argument("--host", default=None, help="bind address (default GARMIN_LOGIN_HOST or 127.0.0.1)")
    s.add_argument("--port", type=int, default=None, help="default GARMIN_LOGIN_PORT or 8795")
    s.add_argument("--hours", type=float, default=24.0, help="give up after this long")
    s.add_argument("--days", type=days_arg, default=14, help="days to sync right after login")
    s.set_defaults(func=cmd_login_web, log="login-web")

    s = sub.add_parser("sync", help="pull the last N days into SQLite")
    s.add_argument("--days", type=days_arg, default=3, help="days back from today (backfill gently: e.g. 30)")
    s.add_argument(
        "--pause", type=float, default=None, help="seconds between API calls (default 0.3, 1.0 above 7 days)"
    )
    s.add_argument("--force", action="store_true", help="ignore the back-off after a rate limit")
    s.set_defaults(func=cmd_sync, log="sync")

    s = sub.add_parser("daemon", help="sync now and then every N minutes (Docker / no scheduler)")
    s.add_argument("--every", type=int, default=60, help="minutes between syncs")
    s.add_argument("--days", type=days_arg, default=3)
    s.add_argument("--pause", type=float, default=None)
    s.set_defaults(func=cmd_daemon, log="sync")

    s = sub.add_parser("status", help="login state, last sync, row counts")
    s.set_defaults(func=cmd_status, log="status")

    s = sub.add_parser("mcp", help="run the read-only MCP server on stdio")
    s.set_defaults(func=cmd_mcp, log="mcp")

    s = sub.add_parser("influx-backfill", help="write every stored day to InfluxDB")
    s.set_defaults(func=cmd_influx_backfill, log="sync")

    s = sub.add_parser("demo-data", help="synthetic data for an EMPTY DB (try it without a Garmin account)")
    s.add_argument("--days", type=days_arg, default=60)
    s.add_argument("--end", help="last day (YYYY-MM-DD), default today")
    s.add_argument("--wipe", action="store_true", help="remove demo data again")
    s.set_defaults(func=cmd_demo_data, log="sync")

    s = sub.add_parser("reparse", help="rebuild tidy tables from stored raw JSON")
    s.set_defaults(func=cmd_reparse, log="sync")

    args = ap.parse_args(argv)
    setup_logging(args.log, args.verbose)
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
