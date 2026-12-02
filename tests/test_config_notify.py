import json
import logging

import pytest

from watch_health import cli, config, notify, web_login


@pytest.fixture
def clean_env(monkeypatch):
    for k in (
        "WATCH_HEALTH_NOTIFY_URL",
        "WATCH_HEALTH_NOTIFY_FORMAT",
        "WATCH_HEALTH_NOTIFY_TOKEN",
        "WATCH_HEALTH_LOGIN_HOST",
        "WATCH_HEALTH_LOGIN_PORT",
        "WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST",
        "WATCH_HEALTH_CONFIG",
    ):
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_notify_off_by_default(clean_env):
    assert not notify.enabled()
    assert notify.build_request("t", "x") is None
    assert notify.send("t", "x") is False


def test_notify_ntfy_format(clean_env):
    clean_env.setenv("WATCH_HEALTH_NOTIFY_URL", "https://ntfy.example/topic")
    clean_env.setenv("WATCH_HEALTH_NOTIFY_TOKEN", "tk")
    r = notify.build_request("Garmin connected ✅", "hello", "high")
    assert r.full_url == "https://ntfy.example/topic" and r.data == b"hello"
    assert r.get_header("Priority") == "high" and r.get_header("Authorization") == "Bearer tk"
    assert r.get_header("Title").startswith("=?UTF-8?B?")


def test_notify_preserves_dashboard_url_and_redacts_secrets(clean_env):
    url = "http://localhost:3000/d/watch-health/watch-health"
    msg = f"Logged in and synced 14 days. Dashboard: {url}"
    assert notify.redact(msg) == msg

    clean_env.setenv("WATCH_HEALTH_NOTIFY_URL", "https://ntfy.example/topic")
    req = notify.build_request("Garmin connected ✅", msg, "high")
    assert req is not None and req.data.decode() == msg

    clean_https = "https://grafana.example.com/d/watch-health/watch-health?orgId=1"
    assert notify.redact(f"See {clean_https}.") == f"See {clean_https}."

    # Secrets in plain text and inside URLs must still be redacted.
    secret_url = (
        "https://alice:s3cret@sso.example.com/login?k=oneTimeKey&token=abc&api_key=xyz&ok=1#access_token=frag99"
    )
    redacted = notify.redact(
        f"fail {secret_url} bearer ghp_1234567890abcdefghijklmnopqrstuv "
        "path https://ntfy.sh/aBcDeFgHiJkLmNoPqRsTuVwXyZ012345 for bob@example.com"
    )
    for leaked in (
        "alice",
        "s3cret",
        "oneTimeKey",
        "abc",
        "xyz",
        "frag99",
        "ghp_",
        "aBcDeFgHiJkLmNoPqRsTuVwXyZ012345",
        "bob@",
    ):
        assert leaked not in redacted, leaked
    assert "sso.example.com/login" in redacted
    assert "ok=1" in redacted
    assert "[redacted]" in redacted and "[email]" in redacted


def test_notify_json_format_and_bad_scheme(clean_env):
    clean_env.setenv("WATCH_HEALTH_NOTIFY_URL", "https://hooks.example/x")
    clean_env.setenv("WATCH_HEALTH_NOTIFY_FORMAT", "json")
    r = notify.build_request("T", "M")
    assert json.loads(r.data) == {"title": "T", "message": "M", "priority": "default"}
    clean_env.setenv("WATCH_HEALTH_NOTIFY_URL", "file:///etc/passwd")
    assert notify.build_request("T", "M") is None


def test_config_file_fills_but_does_not_override(clean_env, tmp_path):
    f = tmp_path / "config.env"
    f.write_text("# comment\nWATCH_HEALTH_LOGIN_PORT=9999\nexport WATCH_HEALTH_LOGIN_HOST='10.0.0.5'\n")
    clean_env.setenv("WATCH_HEALTH_CONFIG", str(f))
    clean_env.setenv("WATCH_HEALTH_LOGIN_HOST", "127.0.0.1")
    config.load_config_file()
    assert config.login_port() == 9999
    assert config.login_host() == "127.0.0.1"


def test_defaults_are_loopback(clean_env):
    assert config.login_host() == "127.0.0.1" and config.is_loopback("127.0.0.1")
    assert config.is_loopback("::1") and not config.is_loopback("192.0.2.10")


def test_bind_policy(clean_env, caplog):
    with pytest.raises(ValueError):
        web_login.check_host("0.0.0.0")  # noqa: S104
    with caplog.at_level(logging.WARNING):
        web_login.check_host("192.0.2.10")
    assert "anyone who can reach" in caplog.text
    clean_env.setenv("WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST", "1")
    web_login.check_host("0.0.0.0")  # noqa: S104


def test_notify_only_on_transition(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a: sent.append(a[0]))
    cli._notify_transition("ok", "auth_failed")
    cli._notify_transition("auth_failed", "auth_failed")
    cli._notify_transition("auth_failed", "ok")
    cli._notify_transition("ok", "ok")
    assert sent == ["Garmin login expired", "Garmin sync is back"]


def test_demo_data_is_marked_blocks_sync_and_wipes(home, fake_garmin):
    from watch_health import db, demo, queries, sync

    conn = db.connect(home.db)
    assert demo.write(conn, days=40) == 40 and demo.is_demo(conn)
    t = queries.trend(conn, ["hrv", "sleep_hours"], 7, 23, None)
    assert t["metrics"]["hrv"]["recent_avg"] < t["metrics"]["hrv"]["baseline_avg"]
    conn.close()
    # a real sync refuses to mix real data into a demo DB
    out = sync.sync(days=2, p=home, pause=0, garmin=fake_garmin())
    assert out["status"] == "demo_data" and "--wipe" in out["message"]
    conn = db.connect(home.db)
    assert demo.wipe(conn) and not demo.is_demo(conn)
    assert conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 0
    conn.close()
    assert sync.sync(days=2, p=home, pause=0, garmin=fake_garmin())["status"] == "ok"
    with pytest.raises(demo.RealDataPresent):
        demo.write(db.connect(home.db), days=5)
    assert demo.wipe(db.connect(home.db)) is False  # never wipes real data
