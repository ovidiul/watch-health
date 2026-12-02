"""Login-page hardening, migrations, time zone, rate-limit back-off, MCP errors, CLI login."""

import http.client
import json
import sqlite3
import threading
from datetime import date, timedelta

import pytest

from watch_health import cli, config, db, mcp_server, notify, queries, sync, web_login

# --------------------------------------------------------------------------- login page


@pytest.fixture
def srv(home):
    s = web_login.LoginServer(("127.0.0.1", 0), home)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def req(s, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    hdrs = {"Host": f"127.0.0.1:{s.server_address[1]}", "Cookie": f"wh_login={s.access_key}", **(headers or {})}
    if body is not None and "Content-Length" not in hdrs:
        hdrs["Content-Length"] = str(len(body))
    for k, v in hdrs.items():
        if v is not None:
            c.putheader(k, v)
    c.endheaders(body.encode() if body else None)
    r = c.getresponse()
    out = r.status, r.read().decode()
    c.close()
    return out


def test_host_header_allowlist(srv):
    assert req(srv, "GET", "/")[0] == 200
    assert req(srv, "GET", "/", headers={"Host": "localhost:8795"})[0] == 200
    assert req(srv, "GET", "/", headers={"Host": "evil.example:8795"})[0] == 421
    assert req(srv, "GET", "/status", headers={"Host": "rebind.attacker.test"})[0] == 421


def test_allowed_hosts_env_and_wildcard(monkeypatch):
    monkeypatch.setenv("WATCH_HEALTH_LOGIN_ALLOWED_HOSTS", "myserver, myserver.tailnet.example")
    hosts = web_login.allowed_hosts("0.0.0.0")  # noqa: S104
    assert "0.0.0.0" not in hosts and {"localhost", "myserver", "myserver.tailnet.example"} <= hosts
    assert web_login.host_only("[::1]:8795") == "::1" and web_login.host_only("Example.ORG:1") == "example.org"


def test_cross_origin_post_refused(srv):
    body = f"csrf={srv.csrf}&email=a%40b.c&password=x"
    st, _ = req(srv, "POST", "/login", body, {"Origin": "http://evil.example"})
    assert st == 403
    # Origin: null (Chrome on Android, same-origin form) passes only with a valid CSRF token.
    st, _ = req(srv, "POST", "/login", "csrf=wrong&email=a%40b.c&password=x", {"Origin": "null"})
    assert st == 403
    st, _ = req(srv, "POST", "/restart", f"csrf={srv.csrf}", {"Origin": "null"})
    assert st == 303
    st, _ = req(srv, "POST", "/restart", f"csrf={srv.csrf}", {"Origin": f"http://127.0.0.1:{srv.server_address[1]}"})
    assert st == 303


def test_content_length_handling(srv):
    assert req(srv, "POST", "/login", "x", {"Content-Length": "abc"})[0] == 400
    assert req(srv, "POST", "/login", "x", {"Content-Length": "-5"})[0] == 400
    assert req(srv, "POST", "/login", "x", {"Content-Length": "999999"})[0] == 413
    assert req(srv, "POST", "/login", None)[0] == 411


def test_restart_needs_post_and_csrf(srv):
    srv.status.phase = "mfa"
    assert req(srv, "GET", "/restart")[0] == 303 and srv.status.phase == "mfa"
    assert req(srv, "POST", "/restart", "csrf=wrong")[0] == 303 and srv.status.phase == "mfa"
    req(srv, "POST", "/restart", f"csrf={srv.csrf}")
    assert srv.status.phase == "idle"


def test_expired_deadline_is_reset_on_start(home, monkeypatch, capsys):
    home.login_deadline_file.write_text("1000\n")  # long expired
    started = {}

    class FakeServer:
        def __init__(self, addr, p, **kw):
            started["yes"] = True
            raise OSError("stop here")

    monkeypatch.setattr(web_login, "LoginServer", FakeServer)
    assert web_login.serve(host="127.0.0.1", port=0, p=home) == 1
    assert started and float(home.login_deadline_file.read_text()) > 1000


def test_wildcard_refusal_is_a_message(home, capsys, monkeypatch):
    monkeypatch.delenv("WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST", raising=False)
    with pytest.raises(SystemExit) as e:
        cli.main(["login-web", "--host", "0.0.0.0"])  # noqa: S104
    assert e.value.code == 2 and "refusing to bind" in capsys.readouterr().err


# --------------------------------------------------------------------------- migrations


def test_migrates_pre_versioning_db(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA)  # what v0 databases look like: tables, user_version 0
    old.execute("INSERT INTO daily (day, steps) VALUES ('2025-01-01', 5)")
    old.commit()
    old.close()
    conn = db.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("SELECT steps FROM daily").fetchone()[0] == 5
    db.set_meta(conn, "k", "v")
    assert db.get_meta(conn, "k") == "v"
    conn.close()
    assert db.connect(path).execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION  # idempotent


def test_refuses_newer_schema(tmp_path):
    path = tmp_path / "new.db"
    c = sqlite3.connect(path)
    c.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 5}")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="newer"):
        db.connect(path)


# --------------------------------------------------------------------------- time zone


def test_today_uses_garmin_tz(monkeypatch):
    monkeypatch.setenv("WATCH_HEALTH_TZ", "Pacific/Kiritimati")  # UTC+14
    east = config.today()
    monkeypatch.setenv("WATCH_HEALTH_TZ", "Pacific/Pago_Pago")  # UTC-11
    west = config.today()
    assert timedelta(days=1) <= east - west <= timedelta(days=2)
    assert sync.day_range(2)[-1] == west.isoformat()
    assert queries.resolve_range(None, None, 1) == (west.isoformat(), west.isoformat())


def test_bad_tz_falls_back(monkeypatch):
    monkeypatch.setenv("WATCH_HEALTH_TZ", "Not/AZone")
    assert config.today()  # no exception


# --------------------------------------------------------------------------- sync errors / back-off


class RateLimited:
    def __getattr__(self, name):
        from garminconnect import GarminConnectTooManyRequestsError

        def f(*a, **k):
            raise GarminConnectTooManyRequestsError("429")

        return f


def test_rate_limit_backs_off_exponentially(home):
    out = sync.sync(days=1, p=home, pause=0, garmin=RateLimited())
    assert out["status"] == "rate_limited" and sync.backoff_remaining(home) > 3500
    assert sync.sync(days=1, p=home, pause=0, garmin=RateLimited())["status"] == "backing_off"
    out = sync.sync(days=1, p=home, pause=0, garmin=RateLimited(), force=True)
    assert out["rate_limit_strikes"] == 2 and sync.backoff_remaining(home) > 7000


def test_good_run_clears_backoff(home, fake_garmin):
    sync.sync(days=1, p=home, pause=0, garmin=RateLimited())
    assert sync.sync(days=1, p=home, pause=0, garmin=fake_garmin(), force=True)["status"] == "ok"
    assert sync.backoff_remaining(home) == 0


def test_unreadable_tokens_are_reported(home):
    home.tokens_dir.mkdir(parents=True, exist_ok=True)
    home.token_file.write_text("{not json")
    out = sync.sync(days=1, p=home, pause=0)
    assert out["status"] in ("error", "auth_failed")
    assert json.loads(home.state_file.read_text())["status"] == out["status"]


def test_days_validation(home):
    with pytest.raises(ValueError):
        sync.sync(days=0, p=home)
    with pytest.raises(SystemExit):
        cli.main(["sync", "--days", "0"])


def test_backfill_pacing():
    assert sync.default_pause(3) < sync.default_pause(30)


# --------------------------------------------------------------------------- MCP and queries


def test_mcp_bad_date_is_readable(home, fake_garmin):
    sync.sync(days=2, p=home, pause=0, garmin=fake_garmin())
    out = mcp_server.get_sleep(start_date="last tuesday")
    assert "YYYY-MM-DD" in out["error"]
    assert "error" in mcp_server.compare_to_baseline(end_date="2025-13-45")
    st = mcp_server.get_sync_status()
    assert st["today"] and st["timezone"]


def test_baseline_excludes_today(home, fake_garmin):
    sync.sync(days=3, p=home, pause=0, garmin=fake_garmin())
    conn = db.connect(home.db, readonly=True)
    t = queries.trend(conn, ["steps"], 7, 28, None)
    assert t["recent"][1] == (config.today() - timedelta(days=1)).isoformat()
    explicit = queries.trend(conn, ["steps"], 7, 28, date.today().isoformat())
    assert explicit["recent"][1] == date.today().isoformat()


# --------------------------------------------------------------------------- notifications


def test_notification_redaction():
    s = notify.redact("failed for jane.doe@example.com token eyJhbGciOiJIUzI1NiJ9.abcdefghijklmnop")
    assert "jane.doe" not in s and "eyJ" not in s and "[email]" in s


# --------------------------------------------------------------------------- terminal login


class FakePending:
    codes = []

    def __init__(self, p):
        self.p = p
        self.mfa_method = "email"

    def start(self, email, password):
        if password == "bad":
            from garminconnect import GarminConnectAuthenticationError

            raise GarminConnectAuthenticationError("401 Unauthorized for " + email)
        return True

    def finish(self, code):
        FakePending.codes.append(code)
        if code != "123456":
            raise RuntimeError("Invalid code")
        self.p.tokens_dir.mkdir(parents=True, exist_ok=True)
        self.p.token_file.write_text('{"x": 1}')

    def discard(self):
        pass


def _login(monkeypatch, password, codes, home):
    import watch_health.auth as auth

    monkeypatch.setattr(auth, "PendingLogin", FakePending)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": password)
    it = iter(codes)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(it))
    FakePending.codes = []
    return cli.cmd_login(cli.argparse.Namespace(email="jane@example.com", days=1, no_sync=True))


def test_terminal_login_retries_code(home, monkeypatch, capsys):
    assert _login(monkeypatch, "ok", ["111", "123 456"], home) == 0
    out = capsys.readouterr().out
    assert "2 tries left" in out and "Logged in" in out and FakePending.codes == ["111", "123456"]


def test_terminal_login_friendly_failure_and_shared_backoff(home, monkeypatch, capsys):
    assert _login(monkeypatch, "bad", [], home) == 1
    out = capsys.readouterr().out
    assert "rejected the email or password" in out and "Traceback" not in out and "jane@example.com" not in out
    assert web_login.Backoff(home.home / "login_failures.json").wait_seconds() > 0
    assert _login(monkeypatch, "ok", ["123456"], home) == 1  # blocked by the shared backoff
    assert "try again at" in capsys.readouterr().out


def test_file_permissions(home, fake_garmin, monkeypatch):
    import os

    monkeypatch.setattr(os, "umask", os.umask)  # main() sets 077; emulate
    old = os.umask(0o077)
    try:
        cli.setup_logging("perm-test")
        sync.sync(days=1, p=home, pause=0, garmin=fake_garmin())
    finally:
        os.umask(old)
    for f in (home.state_file, home.logs / "perm-test.log"):
        assert oct(f.stat().st_mode & 0o777) == "0o600", f


def test_readme_links_are_absolute_and_targets_exist():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    readme = (root / "README.md").read_text()
    assert "https://thinkovi.com/garmin-watch-self-hosted-ai-health-assistant/" in readme
    urls = re.findall(r"!?\[[^\]]*\]\(([^)]+)\)", readme)
    assert urls
    raw_prefix = "https://raw.githubusercontent.com/ovidiul/watch-health/main/"
    blob_prefix = "https://github.com/ovidiul/watch-health/blob/main/"
    tree_prefix = "https://github.com/ovidiul/watch-health/tree/main/"
    for url in urls:
        assert url.startswith(("https://", "http://", "#")), f"relative URL breaks on PyPI: {url}"
        for prefix in (raw_prefix, blob_prefix, tree_prefix):
            if url.startswith(prefix):
                rel = url.removeprefix(prefix).rstrip("/")
                assert (root / rel).exists(), f"missing target for {url}"


def test_package_version_matches_pyproject():
    import tomllib
    from pathlib import Path

    import watch_health

    root = Path(__file__).resolve().parent.parent
    data = tomllib.loads((root / "pyproject.toml").read_text())
    assert watch_health.__version__ == data["project"]["version"]
