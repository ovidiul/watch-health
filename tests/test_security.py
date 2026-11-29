"""Security review fixes: login page access key, connection cap, headers, temp file handling,
SQL whitelist, Influx line escaping, text sanitising, data-dir checks, read-only snapshot."""

import http.client
import os
import threading
from pathlib import Path

import pytest

from watch_health import db, influx, queries, web_login
from watch_health.config import Paths


@pytest.fixture
def srv(home):
    s = web_login.LoginServer(("127.0.0.1", 0), home)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def get(s, path, cookie=None):
    c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
    c.request("GET", path, headers={"Cookie": cookie} if cookie else {})
    r = c.getresponse()
    out = r.status, dict(r.getheaders()), r.read().decode()
    c.close()
    return out


def test_every_route_needs_the_key(srv):
    for path in ("/", "/status", "/restart", "/login", "/nope"):
        assert get(srv, path)[0] == 403, path
    assert get(srv, "/?k=wrong")[0] == 403
    assert get(srv, "/status", cookie="wh_login=wrong")[0] == 403


def test_key_link_sets_strict_cookie(srv):
    st, h, _ = get(srv, f"/?k={srv.access_key}")
    assert st == 303 and h["Location"] == "/"
    cookie = h["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and srv.access_key in cookie
    assert get(srv, "/", cookie=f"wh_login={srv.access_key}")[0] == 200
    assert get(srv, "/status", cookie=f"wh_login={srv.access_key}")[0] == 200


def test_key_is_long_and_per_run(home):
    a = web_login.LoginServer(("127.0.0.1", 0), home)
    b = web_login.LoginServer(("127.0.0.1", 0), home)
    try:
        assert len(a.access_key) >= 40 and a.access_key != b.access_key
    finally:
        a.server_close()
        b.server_close()


def test_security_headers(srv):
    _, h, _ = get(srv, "/", cookie=f"wh_login={srv.access_key}")
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Referrer-Policy"] == "no-referrer"
    assert h["Cross-Origin-Opener-Policy"] == "same-origin"
    csp = h["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp


def test_timeout_and_connection_cap(srv):
    assert web_login.Handler.timeout == 10
    held = [srv._slots.acquire(blocking=False) for _ in range(web_login.MAX_CONNECTIONS)]
    assert all(held)
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=3)
        with pytest.raises((ConnectionError, http.client.RemoteDisconnected, OSError)):
            c.request("GET", "/")
            c.getresponse().read()
    finally:
        for _ in held:
            srv._slots.release()
    assert get(srv, "/status", cookie=f"wh_login={srv.access_key}")[0] == 200


def test_pending_file_never_follows_a_planted_symlink(srv, home, tmp_path):
    target = tmp_path / "victim"
    target.write_text("keep")
    (home.home / "pending_mfa.tmp").symlink_to(target)

    class P:
        client_state = {"x": 1}

    srv.pending = P()
    srv.save_pending()
    assert target.read_text() == "keep"
    assert oct((home.home / "pending_mfa.json").stat().st_mode & 0o777) == "0o600"


def test_table_whitelist_is_explicit(home):
    conn = db.connect(home.db)
    with pytest.raises(ValueError):
        queries.table_range(conn, "raw; DROP TABLE daily", "2025-01-01", "2025-01-02")


def test_influx_strings_have_no_newlines():
    line = influx._line("m", {"type": "a\nb"}, {"name": "evil\nm2 x=1 0\rmore"}, 5)
    assert "\n" not in line and "\r" not in line


def test_clean_text():
    assert queries.clean_text("ok\x00\x1b[2Jhi‮") == "ok[2Jhi"
    assert len(queries.clean_text("x" * 500)) == 100


def test_data_dir_checks(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        Paths(Path.home()).check()
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        Paths(link).ensure()
    Paths(tmp_path / "fine").ensure()
    assert oct((tmp_path / "fine").stat().st_mode & 0o777) == "0o700"


def test_snapshot_is_complete_and_atomic(home, fake_garmin):
    from watch_health import sync

    sync.sync(days=2, p=home, pause=0, garmin=fake_garmin())
    assert home.snapshot.exists() and not home.snapshot.with_suffix(".tmp").exists()
    os.chmod(home.home, 0o555)
    try:
        conn = queries.connect_ro(home.db, home)
        assert conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 2
    finally:
        os.chmod(home.home, 0o700)
