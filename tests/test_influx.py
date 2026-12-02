from watch_health import db, influx, sync


def test_lines_and_write(home, fake_garmin, monkeypatch):
    sync.sync(days=2, p=home, pause=0, garmin=fake_garmin())
    conn = db.connect(home.db)
    days = sync.day_range(2)
    lines = influx.lines_for(conn, "2026-11-01", days[-1])
    daily = [ln for ln in lines if ln.startswith("garmin_daily ")]
    assert len(daily) == 2 and "steps=11234.0" in daily[0] and 'training_status="PRODUCTIVE_1"' in daily[0]
    sleep = [ln for ln in lines if ln.startswith("garmin_sleep ")][0]
    assert "score=84.0" in sleep and "deep_h=1.567" in sleep and 'score_qualifier="GOOD"' in sleep
    assert sleep.endswith(str(influx.day_ts(days[0])))
    hrv = [ln for ln in lines if ln.startswith("garmin_hrv ")][0]
    assert "baseline_balanced_low=50.0" in hrv
    acts = [ln for ln in lines if ln.startswith("garmin_activity,")]
    assert any(ln.startswith("garmin_activity,type=running ") and 'name="Morning Run"' in ln for ln in acts)

    sent = []

    class R:
        status_code = 204
        text = ""

    monkeypatch.setattr(influx.requests, "post", lambda url, **kw: sent.append((url, kw)) or R())
    cfg = {"INFLUX_URL": "http://x:8086", "INFLUX_ORG": "home", "INFLUX_BUCKET": "garmin", "INFLUX_TOKEN": "t0k"}
    n = influx.write(conn, "2026-11-01", days[-1], cfg)
    assert n == len(lines) and sent[0][1]["params"]["bucket"] == "garmin"
    assert sent[0][1]["headers"]["Authorization"] == "Token t0k"


def test_config_from_config_file(tmp_path, monkeypatch):
    from watch_health import config

    for k in ("INFLUX_URL", "INFLUX_ORG", "INFLUX_BUCKET", "INFLUX_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert influx.load_config() is None
    f = tmp_path / "config.env"
    f.write_text("# c\nINFLUX_URL=http://127.0.0.1:8086\nINFLUX_ORG=home\nINFLUX_BUCKET='garmin'\nINFLUX_TOKEN=abc\n")
    monkeypatch.setenv("WATCH_HEALTH_CONFIG", str(f))
    config.load_config_file()
    assert influx.load_config()["INFLUX_BUCKET"] == "garmin"
    monkeypatch.setenv("INFLUX_URL", "")
    assert influx.load_config() is None


def test_escaping():
    assert (
        influx._line("m", {"type": "a b,c"}, {"name": 'x "y"', "v": 1}, 5)
        == 'm,type=a\\ b\\,c name="x \\"y\\"",v=1.0 5'
    )


def test_token_file_and_non_finite_floats(tmp_path, monkeypatch):
    tok = tmp_path / "token"
    tok.write_text("secret-file-token\n")
    monkeypatch.setenv("INFLUX_URL", "http://127.0.0.1:8086")
    monkeypatch.setenv("INFLUX_ORG", "home")
    monkeypatch.setenv("INFLUX_BUCKET", "garmin")
    monkeypatch.delenv("INFLUX_TOKEN", raising=False)
    monkeypatch.setenv("INFLUX_TOKEN_FILE", str(tok))
    assert influx.load_config()["INFLUX_TOKEN"] == "secret-file-token"

    assert influx._field(float("nan")) is None
    assert influx._field(float("inf")) is None
    assert influx._field(float("-inf")) is None
    assert influx._line("m", {}, {"a": float("nan"), "b": float("inf"), "c": 2.5}, 5) == "m c=2.5 5"
