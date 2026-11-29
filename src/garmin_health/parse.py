"""Turn raw Garmin Connect JSON into tidy rows.

Every function here is pure (no network, no DB) so it can be tested with fixture JSON.
Each parser returns ``{table: [row, ...]}``; a row is a dict of column -> value. Missing
values are ``None`` and never overwrite a value already stored (see db.upsert).
Garmin changes field names now and then, so parsers read defensively and the raw JSON
is always kept alongside, so tidy tables can be rebuilt (``garmin-health reparse``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

Rows = dict[str, list[dict[str, Any]]]


def _get(d: Any, *path: Any) -> Any:
    """Safe nested get: _get(d, "a", 0, "b")."""
    cur = d
    for key in path:
        if cur is None:
            return None
        if isinstance(key, int):
            if not isinstance(cur, list) or len(cur) <= key:
                return None
            cur = cur[key]
        else:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(key)
    return cur


def _num(v: Any) -> float | int | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if f.is_integer() else f


def _ms_to_iso(ms: Any, local: bool = False) -> str | None:
    """Garmin epoch-millis to ISO 8601. 'Local' timestamps are wall-clock values
    encoded as if UTC, so we format them without an offset."""
    n = _num(ms)
    if n is None:
        return None
    dt = datetime.fromtimestamp(n / 1000, tz=UTC)
    if local:
        return dt.replace(tzinfo=None).isoformat(timespec="seconds")
    return dt.isoformat(timespec="seconds")


def _first(*vals: Any) -> Any:
    for v in vals:
        if v is not None:
            return v
    return None


# --------------------------------------------------------------------------- daily


def parse_user_summary(day: str, data: dict[str, Any]) -> Rows:
    if not isinstance(data, dict) or not data:
        return {}
    row = {
        "day": day,
        "steps": _num(data.get("totalSteps")),
        "step_goal": _num(data.get("dailyStepGoal")),
        "distance_m": _num(data.get("totalDistanceMeters")),
        "total_kcal": _num(data.get("totalKilocalories")),
        "active_kcal": _num(data.get("activeKilocalories")),
        "floors_up": _num(data.get("floorsAscended")),
        "intensity_min_moderate": _num(data.get("moderateIntensityMinutes")),
        "intensity_min_vigorous": _num(data.get("vigorousIntensityMinutes")),
        "resting_hr": _num(data.get("restingHeartRate")),
        "resting_hr_7d_avg": _num(data.get("lastSevenDaysAvgRestingHeartRate")),
        "min_hr": _num(data.get("minHeartRate")),
        "max_hr": _num(data.get("maxHeartRate")),
        "avg_stress": _num(data.get("averageStressLevel")),
        "max_stress": _num(data.get("maxStressLevel")),
        "stress_high_s": _num(data.get("highStressDuration")),
        "rest_stress_s": _num(data.get("restStressDuration")),
        "bb_high": _num(data.get("bodyBatteryHighestValue")),
        "bb_low": _num(data.get("bodyBatteryLowestValue")),
        "bb_charged": _num(data.get("bodyBatteryChargedValue")),
        "bb_drained": _num(data.get("bodyBatteryDrainedValue")),
        "bb_at_wake": _num(data.get("bodyBatteryAtWakeTime")),
        "bb_most_recent": _num(data.get("bodyBatteryMostRecentValue")),
        "spo2_avg": _num(data.get("averageSpo2")),
        "spo2_low": _num(data.get("lowestSpo2")),
        "resp_waking_avg": _num(data.get("avgWakingRespirationValue")),
        "resp_low": _num(data.get("lowestRespirationValue")),
        "resp_high": _num(data.get("highestRespirationValue")),
    }
    # The summary sometimes carries the calendar date; trust our key but sanity-check.
    return {"daily": [row]}


def parse_stress(day: str, data: dict[str, Any]) -> Rows:
    if not isinstance(data, dict) or not data:
        return {}
    return {
        "daily": [
            {
                "day": day,
                "avg_stress": _num(data.get("avgStressLevel")),
                "max_stress": _num(data.get("maxStressLevel")),
            }
        ]
    }


def _bb_level(sample: Any) -> float | int | None:
    """bodyBatteryValuesArray entries are [ts, level] or [ts, status, level, version]."""
    if not isinstance(sample, list) or len(sample) < 2:
        return None
    if len(sample) >= 3:
        return _num(sample[2])
    return _num(sample[1])


def parse_body_battery(day: str, data: Any) -> Rows:
    """get_body_battery(day) returns a list with one entry per day."""
    entries = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    out = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        d = e.get("date") or e.get("calendarDate") or day
        levels = [lv for lv in (_bb_level(s) for s in (e.get("bodyBatteryValuesArray") or [])) if lv is not None]
        out.append(
            {
                "day": d,
                "bb_charged": _num(e.get("charged")),
                "bb_drained": _num(e.get("drained")),
                "bb_high": max(levels) if levels else None,
                "bb_low": min(levels) if levels else None,
                "bb_start": levels[0] if levels else None,
                "bb_end": levels[-1] if levels else None,
            }
        )
    return {"daily": out} if out else {}


def parse_spo2(day: str, data: dict[str, Any]) -> Rows:
    if not isinstance(data, dict) or not data:
        return {}
    return {
        "daily": [
            {
                "day": day,
                "spo2_avg": _num(data.get("averageSpO2")),
                "spo2_low": _num(data.get("lowestSpO2")),
                "spo2_sleep_avg": _num(data.get("avgSleepSpO2")),
            }
        ]
    }


def parse_respiration(day: str, data: dict[str, Any]) -> Rows:
    if not isinstance(data, dict) or not data:
        return {}
    return {
        "daily": [
            {
                "day": day,
                "resp_waking_avg": _num(data.get("avgWakingRespirationValue")),
                "resp_sleep_avg": _num(data.get("avgSleepRespirationValue")),
                "resp_low": _num(data.get("lowestRespirationValue")),
                "resp_high": _num(data.get("highestRespirationValue")),
            }
        ]
    }


def parse_max_metrics(day: str, data: Any) -> Rows:
    entry = data[0] if isinstance(data, list) and data else data
    generic = _get(entry, "generic")
    if not isinstance(generic, dict):
        return {}
    return {
        "daily": [
            {
                "day": day,
                "vo2max": _num(_first(generic.get("vo2MaxPreciseValue"), generic.get("vo2MaxValue"))),
                "fitness_age": _num(generic.get("fitnessAge")),
            }
        ]
    }


def parse_training_status(day: str, data: dict[str, Any]) -> Rows:
    if not isinstance(data, dict) or not data:
        return {}
    generic = _get(data, "mostRecentVO2Max", "generic") or {}
    status_map = _get(data, "mostRecentTrainingStatus", "latestTrainingStatusData") or {}
    status = None
    if isinstance(status_map, dict) and status_map:
        # Keyed by device id; prefer the primary training device.
        entries = [v for v in status_map.values() if isinstance(v, dict)]
        primary = [v for v in entries if v.get("primaryTrainingDevice")]
        status = (primary or entries or [None])[0]
    acute = _get(status, "acuteTrainingLoadDTO") or {}
    return {
        "daily": [
            {
                "day": day,
                "vo2max": _num(_first(generic.get("vo2MaxPreciseValue"), generic.get("vo2MaxValue"))),
                "training_status": _first(_get(status, "trainingStatusFeedbackPhrase"), _get(status, "trainingStatus")),
                "acute_load": _num(acute.get("dailyTrainingLoadAcute")),
                "chronic_load": _num(acute.get("dailyTrainingLoadChronic")),
                "acwr": _num(acute.get("dailyAcuteChronicWorkloadRatio")),
            }
        ]
    }


# --------------------------------------------------------------------------- sleep


def parse_sleep(day: str, data: dict[str, Any]) -> Rows:
    dto = _get(data, "dailySleepDTO")
    if not isinstance(dto, dict) or not dto.get("sleepTimeSeconds") and not dto.get("sleepStartTimestampGMT"):
        return {}
    scores = dto.get("sleepScores") or {}
    row = {
        "day": dto.get("calendarDate") or day,
        "sleep_start": _ms_to_iso(dto.get("sleepStartTimestampGMT")),
        "sleep_end": _ms_to_iso(dto.get("sleepEndTimestampGMT")),
        "sleep_start_local": _ms_to_iso(dto.get("sleepStartTimestampLocal"), local=True),
        "sleep_end_local": _ms_to_iso(dto.get("sleepEndTimestampLocal"), local=True),
        "total_s": _num(dto.get("sleepTimeSeconds")),
        "deep_s": _num(dto.get("deepSleepSeconds")),
        "light_s": _num(dto.get("lightSleepSeconds")),
        "rem_s": _num(dto.get("remSleepSeconds")),
        "awake_s": _num(dto.get("awakeSleepSeconds")),
        "nap_s": _num(dto.get("napTimeSeconds")),
        "score": _num(_get(scores, "overall", "value")),
        "score_qualifier": _get(scores, "overall", "qualifierKey"),
        "feedback": dto.get("sleepScoreFeedback"),
        "avg_spo2": _num(dto.get("averageSpO2Value")),
        "low_spo2": _num(dto.get("lowestSpO2Value")),
        "avg_resp": _num(dto.get("averageRespirationValue")),
        "avg_stress": _num(dto.get("avgSleepStress")),
        "avg_overnight_hrv": _num(data.get("avgOvernightHrv")),
        "hrv_status": data.get("hrvStatus"),
        "resting_hr": _num(data.get("restingHeartRate")),
        "bb_change": _num(data.get("bodyBatteryChange")),
    }
    return {"sleep": [row]}


# --------------------------------------------------------------------------- HRV


def parse_hrv(day: str, data: dict[str, Any] | None) -> Rows:
    s = _get(data, "hrvSummary")
    if not isinstance(s, dict) or not s:
        return {}
    base = s.get("baseline") or {}
    return {
        "hrv": [
            {
                "day": s.get("calendarDate") or day,
                "last_night_avg": _num(s.get("lastNightAvg")),
                "last_night_5min_high": _num(s.get("lastNight5MinHigh")),
                "weekly_avg": _num(s.get("weeklyAvg")),
                "baseline_low_upper": _num(base.get("lowUpper")),
                "baseline_balanced_low": _num(base.get("balancedLow")),
                "baseline_balanced_upper": _num(base.get("balancedUpper")),
                "status": s.get("status"),
                "feedback": s.get("feedbackPhrase"),
            }
        ]
    }


# --------------------------------------------------------------------------- readiness


def parse_training_readiness(day: str, data: Any) -> Rows:
    """Store the morning (after-wake) reading as the day's readiness, as the Morning
    Report shows it; fall back to the earliest reading of the day."""
    entries = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    entries = [e for e in entries if isinstance(e, dict) and e.get("score") is not None]
    if not entries:
        return {}
    morning = [e for e in entries if e.get("inputContext") == "AFTER_WAKEUP_RESET"]
    chosen = morning[0] if morning else sorted(entries, key=lambda e: str(e.get("timestamp") or ""))[0]
    latest = sorted(entries, key=lambda e: str(e.get("timestamp") or ""))[-1]
    return {
        "readiness": [
            {
                "day": chosen.get("calendarDate") or day,
                "score": _num(chosen.get("score")),
                "level": chosen.get("level"),
                "feedback": _first(chosen.get("feedbackLong"), chosen.get("feedbackShort")),
                "input_context": chosen.get("inputContext"),
                "timestamp": chosen.get("timestampLocal") or chosen.get("timestamp"),
                "sleep_score": _num(chosen.get("sleepScore")),
                "sleep_factor_pct": _num(chosen.get("sleepScoreFactorPercent")),
                "recovery_time_min": _num(chosen.get("recoveryTime")),
                "recovery_factor_pct": _num(chosen.get("recoveryTimeFactorPercent")),
                "hrv_factor_pct": _num(chosen.get("hrvFactorPercent")),
                "hrv_weekly_avg": _num(chosen.get("hrvWeeklyAverage")),
                "acute_load": _num(chosen.get("acuteLoad")),
                "acwr_factor_pct": _num(chosen.get("acwrFactorPercent")),
                "stress_history_factor_pct": _num(chosen.get("stressHistoryFactorPercent")),
                "sleep_history_factor_pct": _num(chosen.get("sleepHistoryFactorPercent")),
                "latest_score": _num(latest.get("score")),
            }
        ]
    }


# --------------------------------------------------------------------------- activities


def parse_activity(data: dict[str, Any]) -> Rows:
    if not isinstance(data, dict) or data.get("activityId") is None:
        return {}
    start_local = data.get("startTimeLocal")
    return {
        "activities": [
            {
                "activity_id": int(data["activityId"]),
                "day": str(start_local)[:10] if start_local else None,
                "start_local": start_local,
                "start_gmt": data.get("startTimeGMT"),
                "name": data.get("activityName"),
                "type": _get(data, "activityType", "typeKey"),
                "duration_s": _num(data.get("duration")),
                "moving_s": _num(data.get("movingDuration")),
                "distance_m": _num(data.get("distance")),
                "avg_speed_mps": _num(data.get("averageSpeed")),
                "avg_hr": _num(data.get("averageHR")),
                "max_hr": _num(data.get("maxHR")),
                "calories": _num(data.get("calories")),
                "elevation_gain_m": _num(data.get("elevationGain")),
                "avg_cadence": _num(
                    _first(
                        data.get("averageRunningCadenceInStepsPerMinute"),
                        data.get("averageBikingCadenceInRevPerMinute"),
                    )
                ),
                "aerobic_te": _num(data.get("aerobicTrainingEffect")),
                "anaerobic_te": _num(data.get("anaerobicTrainingEffect")),
                "te_label": data.get("trainingEffectLabel"),
                "training_load": _num(data.get("activityTrainingLoad")),
                "vo2max": _num(data.get("vO2MaxValue")),
            }
        ]
    }


# Endpoint name -> parser(day, payload). "activity" is keyed by activity id, not day.
DAY_PARSERS: dict[str, Callable[[str, Any], Rows]] = {
    "user_summary": parse_user_summary,
    "stress": parse_stress,
    "body_battery": parse_body_battery,
    "spo2": parse_spo2,
    "respiration": parse_respiration,
    "max_metrics": parse_max_metrics,
    "training_status": parse_training_status,
    "sleep": parse_sleep,
    "hrv": parse_hrv,
    "training_readiness": parse_training_readiness,
}


def parse_any(endpoint: str, key: str, payload: Any) -> Rows:
    if endpoint == "activity":
        return parse_activity(payload)
    parser = DAY_PARSERS.get(endpoint)
    return parser(key, payload) if parser else {}
