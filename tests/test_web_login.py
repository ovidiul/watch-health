import http.client
import json
import threading
import time
import urllib.parse

import pytest

from watch_health import web_login


class FakePending:
    instances = []

    def __init__(self, p):
        self.p = p
        self.seen_password = None
        self.mfa_method = "email"
        self.discarded = False
        FakePending.instances.append(self)

    @property
    def client_state(self):
        return {"method": "email", "cookies": [{"name": "SESSION", "value": "x"}]}

    @classmethod
    def from_state(cls, state, p):
        obj = cls(p)
        obj.restored = state
        return obj

    def start(self, email, password):
        self.seen_password = password
        if password == "bad":
            from garminconnect import GarminConnectAuthenticationError

            raise GarminConnectAuthenticationError(
                "Authentication failed (401 Unauthorized). Possible causes:\n  • Incorrect email or password\n"
                "Original error: 401 Unauthorized (Invalid Username or Password) for a@b.c / bad"
            )
        return True  # needs MFA

    def finish(self, code):
        if code != "123456":
            from garminconnect import GarminConnectAuthenticationError

            raise GarminConnectAuthenticationError("Widget MFA failed: Invalid code")
        self.p.tokens_dir.mkdir(parents=True, exist_ok=True)
        self.p.token_file.write_text('{"fake": true}')

    def discard(self):
        self.discarded = True


class Client:
    def __init__(self, srv):
        self.srv = srv
        self.port = srv.server_address[1]

    def req(self, method, path, data=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        hdr = {"Content-Type": "application/x-www-form-urlencoded"} if body else {}
        hdr["Cookie"] = f"wh_login={self.srv.access_key}"
        c.request(method, path, body=body, headers=hdr)
        r = c.getresponse()
        out = (r.status, r.getheader("Location"), r.read().decode())
        c.close()
        return out

    def get(self, path="/"):
        return self.req("GET", path)

    def post(self, path, **data):
        st, loc, _ = self.req("POST", path, {"csrf": self.srv.csrf, **data})
        assert st == 303 and loc == "/"
        return self.get("/")[2]

    def status(self):
        return json.loads(self.get("/status")[2])


@pytest.fixture
def server(home, monkeypatch):
    monkeypatch.setattr(web_login, "PendingLogin", FakePending)
    FakePending.instances.clear()
    notes = []
    sync_gate = threading.Event()

    def sync_fn(progress):
        for i in range(1, 4):
            progress(i, 3, f"2026-11-2{i}")
            sync_gate.wait(2)
        return {"status": "ok", "errors": 0}

    def make(**kw):
        srv = web_login.LoginServer(
            ("127.0.0.1", 0), home, sync_fn=sync_fn, notify_fn=lambda t, x: notes.append((t, x)), **kw
        )
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        made.append(srv)
        return srv

    made = []
    yield make, notes, sync_gate
    for s in made:
        s.shutdown()
        s.server_close()


def test_refuses_wildcard_bind(home):
    with pytest.raises(ValueError):
        web_login.serve(host="0.0.0.0", p=home)


def test_already_logged_in_exits(home):
    home.tokens_dir.mkdir(parents=True, exist_ok=True)
    home.token_file.write_text("{}x")
    assert web_login.serve(host="127.0.0.1", port=0, p=home) == 0


def test_deadline_persisted(home):
    assert web_login.read_or_set_deadline(home, 1) == web_login.read_or_set_deadline(home, 48)


def test_mask_email():
    assert web_login.mask_email("jane@example.com") == "j***@example.com"
    assert web_login.mask_email("ab@x.ro") == "a**@x.ro"


def test_full_flow(server, home):
    make, notes, gate = server
    srv = make()
    c = Client(srv)
    page = c.get()[2]
    assert 'type="password"' in page and "Password checked" in page

    # wrong password: plain reason, retry time, phone notification
    page = c.post("/login", email="jane@example.com", password="bad")
    assert "rejected the email or password" in page and "try again at" in page
    assert notes and notes[-1][0] == "Garmin login needs you" and "bad" not in notes[-1][1]
    assert c.status()["steps"][0]["state"] == "error"
    srv.backoff.reset()

    page = c.post("/login", email="jane@example.com", password="s3cret")
    assert "Password accepted. Garmin emailed a code to j***@example.com at" in page
    assert "Enter the newest one" in page and 'name="code"' in page and "s3cret" not in page
    n_logins = len(FakePending.instances)

    # reload and a double submit of the password form change nothing and resend nothing
    assert 'name="code"' in c.get()[2]
    page = c.post("/login", email="jane@example.com", password="s3cret")
    assert 'name="code"' in page and "ignored" in page
    assert len(FakePending.instances) == n_logins

    # pending state is on disk (0600), without the password
    pf = home.home / "pending_mfa.json"
    assert oct(pf.stat().st_mode & 0o777) == "0o600" and "s3cret" not in pf.read_text()

    page = c.post("/mfa", code="999999")
    assert "accept that code" in page and "2 tries left" in page

    page = c.post("/mfa", code="123 456")
    assert "Fetching your data" in page and 'http-equiv="refresh"' in page
    st = c.status()
    assert st["phase"] == "syncing" and [s["state"] for s in st["steps"]][:4] == ["done"] * 4
    assert not pf.exists()
    gate.set()
    assert srv.finished.wait(5)
    page = c.get()[2]
    assert "All done" in page and "watch-health/watch-health" in page and "refresh" not in page
    assert c.status()["steps"][-1]["state"] == "done"
    assert notes[-1][0] == "Garmin connected ✅"
    # forms are inert after success
    assert "All done" in c.post("/login", email="x@y.z", password="s3cret")


def test_pending_survives_restart(server, home):
    make, notes, gate = server
    srv = make()
    Client(srv).post("/login", email="jane@example.com", password="ok")
    srv2 = make()  # "restarted service"
    c2 = Client(srv2)
    page = c2.get()[2]
    assert "Password accepted" in page and 'name="code"' in page
    assert FakePending.instances[-1].restored["method"] == "email"
    gate.set()
    c2.post("/mfa", code="123456")
    assert srv2.finished.wait(5)


def test_stale_pending_dropped(home, monkeypatch):
    monkeypatch.setattr(web_login, "PendingLogin", FakePending)
    pf = home.home / "pending_mfa.json"
    pf.write_text(json.dumps({"state": {"x": 1}, "code_sent_at": time.time() - 3600}))
    srv = web_login.LoginServer(("127.0.0.1", 0), home)
    try:
        assert srv.pending is None and not pf.exists()
    finally:
        srv.server_close()


def test_mfa_gives_up_after_three_codes(server):
    make, notes, gate = server
    srv = make()
    c = Client(srv)
    c.post("/login", email="a@b.c", password="ok")
    for _ in range(2):
        assert "tries left" in c.post("/mfa", code="1") or "try left" in c.get()[2]
    page = c.post("/mfa", code="1")
    assert "cancelled" in page and 'type="password"' in page and "try again at" in page
    assert srv.pending is None and notes[-1][0] == "Garmin login needs you"
    # backoff: password form submits are not sent to Garmin
    n = len(FakePending.instances)
    c.post("/login", email="a@b.c", password="ok")
    assert len(FakePending.instances) == n


def test_restart_link_starts_over(server):
    make, notes, gate = server
    srv = make()
    c = Client(srv)
    c.post("/login", email="a@b.c", password="ok")
    assert c.get("/restart")[0] == 303 and srv.pending is not None  # GET no longer restarts
    st, loc, _ = c.req("POST", "/restart", {"csrf": srv.csrf})
    assert st == 303 and srv.pending is None and 'type="password"' in c.get()[2]


def test_backoff_schedule_and_persistence(home):
    b = web_login.Backoff(home.home / "lf.json")
    t0 = 1_000_000.0
    assert b.wait_seconds(t0) == 0
    b.record_failure(t0)
    assert b.wait_seconds(t0) == 60
    b.record_failure(t0 + 60)
    assert b.wait_seconds(t0 + 60) == 120
    for k in range(3):
        b.record_failure(t0 + 1000 + k)
    assert b.wait_seconds(t0 + 1002) == 900
    assert web_login.Backoff(home.home / "lf.json").wait_seconds(t0 + 1002) == 900
    for k in range(3):
        b.record_failure(t0 + 5000 + k)
    assert b.wait_seconds(t0 + 6000) > 3600
    assert b.wait_seconds(t0 + 2 * 86400) == 0


def test_describe_error_redacts():
    e = RuntimeError("boom for me@x.com with hunter2 Possible causes: a b Original error: 401 thing")
    s = web_login.describe_error(e, "me@x.com", "hunter2")
    assert "me@x.com" not in s and "hunter2" not in s and "401 thing" in s and "a b" not in s


def test_ipv6_loopback_bind_and_request(home):
    import errno
    import socket

    if not socket.has_ipv6:
        pytest.skip("IPv6 not supported")
    try:
        srv = web_login.LoginServer(("::1", 0), home)
    except OSError as e:
        if e.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
            pytest.skip(f"IPv6 loopback unavailable: {e}")
        raise
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        assert srv.address_family == socket.AF_INET6
        port = srv.server_address[1]
        conn = http.client.HTTPConnection("::1", port, timeout=5)
        conn.request("GET", "/status", headers={"Host": f"[::1]:{port}", "Cookie": f"wh_login={srv.access_key}"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode())
        conn.close()
        assert resp.status == 200 and body["phase"] == "idle"
    finally:
        srv.shutdown()
        srv.server_close()


def test_dashboard_url_and_tz_dynamic_and_scheme_validated(server, monkeypatch):
    make, notes, gate = server
    monkeypatch.setenv("WATCH_HEALTH_DASHBOARD_URL", "https://dash.example.com/d/watch-health/watch-health")
    monkeypatch.setenv("WATCH_HEALTH_TZ", "UTC")
    assert web_login.dashboard_url() == "https://dash.example.com/d/watch-health/watch-health"
    assert web_login.tz_label() == "UTC"
    assert web_login.hhmm(0) == ""
    assert web_login.hhmm(3600) == "01:00"

    srv = make()
    c = Client(srv)
    gate.set()
    srv.start_success()
    assert srv.finished.wait(5)
    assert c.status()["dashboard"] == "https://dash.example.com/d/watch-health/watch-health"
    assert 'href="https://dash.example.com/d/watch-health/watch-health"' in c.get("/")[2]
    assert "https://dash.example.com/d/watch-health/watch-health" in notes[-1][1]

    # Non-http(s) schemes must be rejected.
    monkeypatch.setenv("WATCH_HEALTH_DASHBOARD_URL", "javascript:alert(1)")
    assert web_login.dashboard_url() is None
    assert c.status()["dashboard"] is None
    page = c.get("/")[2]
    assert "javascript:" not in page and 'class="big"' not in page


def test_atomic_state_writes_mode_and_no_tmp(home):
    from watch_health import sync

    b = web_login.Backoff(home.home / "login_failures.json")
    b.record_failure(1_000_000.0)
    web_login.read_or_set_deadline(home, 1)
    sync.write_state(home, status="ok")
    for f in (home.home / "login_failures.json", home.login_deadline_file, home.state_file):
        assert oct(f.stat().st_mode & 0o777) == "0o600", f
    assert not list(home.home.glob("*.tmp"))
