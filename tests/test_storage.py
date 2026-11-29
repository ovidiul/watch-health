import json

from conftest import load

from garmin_health import db, queries, sync

D = "2026-11-27"


def test_store_raw_and_tidy(home):
    conn = db.connect(home.db)
    assert db.store_raw(conn, "user_summary", D, load("user_summary"))
    assert db.store_raw(conn, "sleep", D, load("sleep"))
    assert not db.store_raw(conn, "hrv", D, {})  # empty payload: nothing stored
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM raw").fetchone()[0] == 2
    assert conn.execute("SELECT steps FROM daily WHERE day=?", (D,)).fetchone()[0] == 11234
    assert conn.execute("SELECT score FROM sleep WHERE day=?", (D,)).fetchone()[0] == 84
    assert oct(home.db.stat().st_mode & 0o777) == "0o600"


def test_upsert_is_idempotent_and_null_safe(home):
    conn = db.connect(home.db)
    for _ in range(3):
        db.store_raw(conn, "user_summary", D, load("user_summary"))
    # A later endpoint with a missing value must not erase what we have.
    db.store_raw(conn, "stress", D, {"calendarDate": D, "avgStressLevel": None, "maxStressLevel": 90})
    conn.commit()
    rows = conn.execute("SELECT avg_stress, max_stress FROM daily").fetchall()
    assert len(rows) == 1
    assert tuple(rows[0]) == (27, 90)
    assert conn.execute("SELECT COUNT(*) FROM raw").fetchone()[0] == 2


def test_new_values_overwrite(home):
    conn = db.connect(home.db)
    db.store_raw(conn, "user_summary", D, load("user_summary"))
    db.store_raw(conn, "user_summary", D, dict(load("user_summary"), totalSteps=15000))
    assert conn.execute("SELECT steps FROM daily").fetchone()[0] == 15000
    payload = json.loads(conn.execute("SELECT payload FROM raw").fetchone()[0])
    assert payload["totalSteps"] == 15000


def test_reparse_rebuilds_tidy(home):
    conn = db.connect(home.db)
    db.store_raw(conn, "hrv", D, load("hrv"))
    conn.execute("DELETE FROM hrv")
    conn.commit()
    db.reparse_all(conn)
    assert conn.execute("SELECT last_night_avg FROM hrv").fetchone()[0] == 58


def test_sync_with_fake_client(home, fake_garmin):
    g = fake_garmin(fail={"spo2"})
    res = sync.sync(days=3, p=home, pause=0, garmin=g)
    assert res["status"] == "ok"
    assert res["errors"] == 3  # spo2 failed each day, the rest carried on
    conn = db.connect(home.db)
    assert conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM sleep").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 2
    # Running it again changes nothing in row counts.
    sync.sync(days=3, p=home, pause=0, garmin=fake_garmin())
    assert conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM raw WHERE endpoint='activity'").fetchone()[0] == 2
    assert json.loads(home.state_file.read_text())["status"] == "ok"


def test_sync_not_logged_in_is_quiet(home):
    assert sync.sync(days=1, p=home)["status"] == "not_logged_in"
    assert not home.db.exists()


def test_queries(home, fake_garmin):
    sync.sync(days=10, p=home, pause=0, garmin=fake_garmin())
    conn = db.connect(home.db, readonly=True)
    days = sync.day_range(10)
    s, e = days[0], days[-1]
    summary = queries.daily_summary(conn, s, e)
    assert len(summary) == 10
    assert summary[-1]["sleep"]["score"] == 84 and summary[-1]["hrv"]["status"] == "BALANCED"
    bb = queries.body_battery(conn, s, e, samples=True)
    assert bb[-1]["samples"][0][1] == 30
    acts = queries.activities(conn, "2026-11-01", "2026-11-30", "run")
    assert acts[0]["pace_per_km"] == "4:47"
    t = queries.trend(conn, ["resting_hr", "sleep_hours", "nope"], 3, 7, e)
    assert t["metrics"]["resting_hr"]["recent_avg"] == 49
    assert t["metrics"]["sleep_hours"]["unit"] == "hours"
    assert "error" in t["metrics"]["nope"]
    assert t["garmin_hrv_baseline"]["baseline_balanced_low"] == 50
    st = queries.sync_status(conn)
    assert st["days_stored"] == 10 and st["last_run"]["status"] == "ok"


def test_resolve_range():
    assert queries.resolve_range("2026-11-01", "2026-11-07") == ("2026-11-01", "2026-11-07")
    assert queries.resolve_range("2026-11-07", "2026-11-01") == ("2026-11-01", "2026-11-07")
    s, e = queries.resolve_range(None, "2026-11-07", 7)
    assert s == "2026-11-01"
