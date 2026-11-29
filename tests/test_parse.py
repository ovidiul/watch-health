from conftest import load

from garmin_health import parse

D = "2026-11-27"


def test_user_summary():
    row = parse.parse_user_summary(D, load("user_summary"))["daily"][0]
    assert row["steps"] == 11234
    assert row["resting_hr"] == 49
    assert row["bb_high"] == 88 and row["bb_low"] == 21 and row["bb_at_wake"] == 86
    assert row["avg_stress"] == 27
    assert row["spo2_avg"] == 95


def test_sleep_stages_and_score():
    row = parse.parse_sleep(D, load("sleep"))["sleep"][0]
    assert row["day"] == D
    assert row["score"] == 84 and row["score_qualifier"] == "GOOD"
    assert (row["deep_s"], row["light_s"], row["rem_s"], row["awake_s"]) == (5640, 14460, 6720, 1020)
    assert row["sleep_start"].startswith("2026-11-26T22:16")
    assert row["sleep_end_local"] == "2026-11-27T08:00:00"
    assert row["avg_overnight_hrv"] == 58 and row["hrv_status"] == "BALANCED"


def test_sleep_empty_day_yields_nothing():
    assert parse.parse_sleep(D, {"dailySleepDTO": {"calendarDate": D, "sleepTimeSeconds": None}}) == {}
    assert parse.parse_sleep(D, {}) == {}


def test_hrv_baseline():
    row = parse.parse_hrv(D, load("hrv"))["hrv"][0]
    assert row["last_night_avg"] == 58 and row["weekly_avg"] == 55
    assert (row["baseline_balanced_low"], row["baseline_balanced_upper"]) == (50, 62)
    assert row["status"] == "BALANCED"
    assert parse.parse_hrv(D, None) == {}


def test_body_battery_both_sample_shapes():
    four = parse.parse_body_battery(D, load("body_battery"))["daily"][0]
    assert (four["bb_high"], four["bb_low"], four["bb_start"], four["bb_end"]) == (88, 24, 30, 24)
    assert four["bb_charged"] == 61
    two = parse.parse_body_battery("2026-11-28", load("body_battery_pairs"))["daily"][0]
    assert two["day"] == "2026-11-28" and two["bb_high"] == 74 and two["bb_end"] == 60


def test_readiness_prefers_morning_reading():
    row = parse.parse_training_readiness(D, load("training_readiness"))["readiness"][0]
    assert row["score"] == 78 and row["level"] == "HIGH"
    assert row["input_context"] == "AFTER_WAKEUP_RESET"
    assert row["feedback"] == "WELL_RECOVERED"
    assert row["latest_score"] == 55


def test_readiness_without_context_uses_earliest():
    data = [dict(e, inputContext=None) for e in load("training_readiness")]
    row = parse.parse_training_readiness(D, data)["readiness"][0]
    assert row["score"] == 78  # 06:41 reading comes first


def test_vo2max_and_status():
    ts = parse.parse_training_status(D, load("training_status"))["daily"][0]
    assert ts["vo2max"] == 52.6 and ts["training_status"] == "PRODUCTIVE_1" and ts["acwr"] == 1.1
    mm = parse.parse_max_metrics(D, load("max_metrics"))["daily"][0]
    assert mm["vo2max"] == 52.6 and mm["fitness_age"] == 31


def test_spo2_respiration():
    s = parse.parse_spo2(D, load("spo2"))["daily"][0]
    assert s["spo2_sleep_avg"] == 94
    r = parse.parse_respiration(D, load("respiration"))["daily"][0]
    assert r["resp_sleep_avg"] == 13 and r["resp_waking_avg"] == 14


def test_activity():
    run, strength = load("activities")
    row = parse.parse_activity(run)["activities"][0]
    assert row["activity_id"] == 21000000001 and row["day"] == D and row["type"] == "running"
    assert row["avg_cadence"] == 172.3 and row["training_load"] == 128.5
    assert parse.parse_activity(strength)["activities"][0]["distance_m"] is None
    assert parse.parse_activity({}) == {}


def test_garbage_is_ignored():
    for name, fn in parse.DAY_PARSERS.items():
        assert fn(D, None) == {}, name
        assert fn(D, "nope") == {}, name
