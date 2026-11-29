"""Generate deploy/grafana/garmin-health.json (Grafana, Flux over InfluxDB bucket 'garmin').

Run: python deploy/grafana/make_dashboard.py. Writes deploy/grafana/dashboards/garmin-health.json,
which docker compose provisions into Grafana (datasource uid "garmin-influx").
Phone-first: stat tiles 2-across on a phone
(Grafana stacks panels to full width there), every chart full width.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DS = {"type": "influxdb", "uid": os.environ.get("GRAFANA_DS_UID", "garmin-influx")}
BUCKET = os.environ.get("INFLUX_BUCKET", "garmin")


def flux(meas: str, fields: list[str], agg_last: bool = False) -> str:
    cond = " or ".join(f'r._field == "{f}"' for f in fields)
    q = (
        f'from(bucket: "{BUCKET}")\n'
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        f'  |> filter(fn: (r) => r._measurement == "{meas}" and ({cond}))\n'
        '  |> keep(columns: ["_time", "_value", "_field"])\n'
    )
    if agg_last:
        q += "  |> last()\n"
    return q


def target(q: str, ref: str = "A") -> dict:
    return {"refId": ref, "datasource": DS, "query": q}


def rename(mapping: dict[str, str], colors: dict[str, str] | None = None, extra: dict[str, list] | None = None) -> list:
    out = []
    for field, name in mapping.items():
        props = [{"id": "displayName", "value": name}]
        if colors and field in colors:
            props.append({"id": "color", "value": {"mode": "fixed", "fixedColor": colors[field]}})
        props += (extra or {}).get(field, [])
        out.append({"matcher": {"id": "byName", "options": field}, "properties": props})
    return out


_id = 0


def nid() -> int:
    global _id
    _id += 1
    return _id


def stat(title, meas, field, x, y, unit="none", thresholds=None, decimals=0, w=4):
    return {
        "id": nid(),
        "type": "stat",
        "title": title,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": 4},
        "targets": [target(flux(meas, [field], agg_last=True))],
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": "value",
            "graphMode": "none",
            "textMode": "value",
            "justifyMode": "center",
        },
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "decimals": decimals,
                "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "text", "value": None}]},
                "color": {"mode": "thresholds"},
            },
            "overrides": [],
        },
    }


def steps(*pairs):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in pairs]}


def ts(title, y, h, targets, overrides, unit="none", bars=False, stack=False, minv=None, maxv=None, desc=""):
    custom = {
        "drawStyle": "bars" if bars else "line",
        "lineWidth": 2,
        "fillOpacity": 80 if bars else 0,
        "pointSize": 5,
        "showPoints": "auto",
        "spanNulls": True,
        "barAlignment": 0,
        "stacking": {"mode": "normal" if stack else "none", "group": "A"},
    }
    d = {"unit": unit, "custom": custom}
    if minv is not None:
        d["min"] = minv
    if maxv is not None:
        d["max"] = maxv
    return {
        "id": nid(),
        "type": "timeseries",
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": h},
        "targets": targets,
        "options": {
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "none"},
        },
        "fieldConfig": {"defaults": d, "overrides": overrides},
    }


def build() -> dict:
    panels = []
    # --- today / last night (stat tiles, 6 across on desktop) ---
    panels += [
        stat(
            "Sleep score", "garmin_sleep", "score", 0, 0, thresholds=steps((None, "red"), (60, "orange"), (80, "green"))
        ),
        stat("HRV (ms)", "garmin_hrv", "last_night_avg", 4, 0),
        stat(
            "Body Battery at wake",
            "garmin_daily",
            "bb_at_wake",
            8,
            0,
            thresholds=steps((None, "red"), (50, "orange"), (75, "green")),
        ),
        stat("Resting HR", "garmin_daily", "resting_hr", 12, 0, unit="bpm"),
        stat(
            "Readiness",
            "garmin_readiness",
            "score",
            16,
            0,
            thresholds=steps((None, "red"), (25, "orange"), (50, "yellow"), (75, "green")),
        ),
        stat("Steps", "garmin_daily", "steps", 20, 0, unit="short"),
    ]
    y = 4
    panels.append(
        ts(
            "Sleep stages and score",
            y,
            9,
            [
                target(flux("garmin_sleep", ["deep_h", "light_h", "rem_h", "awake_h"]), "A"),
                target(flux("garmin_sleep", ["score"]), "B"),
            ],
            rename(
                {"deep_h": "Deep", "light_h": "Light", "rem_h": "REM", "awake_h": "Awake"},
                {"deep_h": "#1f3d8a", "light_h": "#5b8def", "rem_h": "#b072d1", "awake_h": "#e8a33b"},
            )
            + rename(
                {"score": "Sleep score"},
                {"score": "#73bf69"},
                {
                    "score": [
                        {"id": "custom.axisPlacement", "value": "right"},
                        {"id": "unit", "value": "none"},
                        {"id": "custom.drawStyle", "value": "line"},
                        {"id": "custom.stacking", "value": {"mode": "none"}},
                        {"id": "custom.fillOpacity", "value": 0},
                        {"id": "min", "value": 0},
                        {"id": "max", "value": 100},
                    ]
                },
            ),
            unit="h",
            bars=True,
            stack=True,
            minv=0,
            desc="Hours per stage (bars, left) and Garmin sleep score (line, right). Day = the morning you woke up.",
        )
    )
    y += 9
    band = [
        {"id": "custom.fillBelowTo", "value": "Balanced low"},
        {"id": "custom.lineWidth", "value": 0},
        {"id": "custom.fillOpacity", "value": 20},
        {"id": "custom.hideFrom", "value": {"legend": False, "tooltip": False, "viz": False}},
    ]
    panels.append(
        ts(
            "HRV with baseline",
            y,
            8,
            [
                target(
                    flux(
                        "garmin_hrv",
                        ["last_night_avg", "weekly_avg", "baseline_balanced_low", "baseline_balanced_upper"],
                    )
                )
            ],
            rename(
                {
                    "last_night_avg": "Last night",
                    "weekly_avg": "7-day avg",
                    "baseline_balanced_upper": "Balanced high",
                    "baseline_balanced_low": "Balanced low",
                },
                {
                    "last_night_avg": "#5794f2",
                    "weekly_avg": "#ff9830",
                    "baseline_balanced_upper": "#73bf69",
                    "baseline_balanced_low": "#73bf69",
                },
                {"baseline_balanced_upper": band, "baseline_balanced_low": [{"id": "custom.lineWidth", "value": 0}]},
            ),
            unit="ms",
            desc="Overnight HRV against Garmin's personal balanced band (green).",
        )
    )
    y += 8
    panels.append(
        ts(
            "Body Battery",
            y,
            8,
            [target(flux("garmin_daily", ["bb_high", "bb_low", "bb_at_wake", "bb_charged", "bb_drained"]))],
            rename(
                {
                    "bb_high": "High",
                    "bb_low": "Low",
                    "bb_at_wake": "At wake",
                    "bb_charged": "Charged",
                    "bb_drained": "Drained",
                },
                {
                    "bb_high": "#73bf69",
                    "bb_low": "#f2495c",
                    "bb_at_wake": "#5794f2",
                    "bb_charged": "#96d98d",
                    "bb_drained": "#ff9830",
                },
                {
                    "bb_charged": [
                        {"id": "custom.drawStyle", "value": "bars"},
                        {"id": "custom.fillOpacity", "value": 40},
                    ],
                    "bb_drained": [
                        {"id": "custom.drawStyle", "value": "bars"},
                        {"id": "custom.fillOpacity", "value": 40},
                    ],
                },
            ),
            minv=0,
            maxv=100,
        )
    )
    y += 8
    panels.append(
        ts(
            "Resting heart rate",
            y,
            7,
            [target(flux("garmin_daily", ["resting_hr", "resting_hr_7d_avg"]))],
            rename(
                {"resting_hr": "Resting HR", "resting_hr_7d_avg": "7-day avg"},
                {"resting_hr": "#f2495c", "resting_hr_7d_avg": "#8e8e8e"},
            ),
            unit="bpm",
        )
    )
    y += 7
    panels.append(
        ts(
            "Stress",
            y,
            7,
            [target(flux("garmin_daily", ["avg_stress", "max_stress"]))],
            rename(
                {"avg_stress": "Average", "max_stress": "Max"},
                {"avg_stress": "#ff9830", "max_stress": "#8e8e8e"},
                {
                    "avg_stress": [
                        {"id": "custom.drawStyle", "value": "bars"},
                        {"id": "custom.fillOpacity", "value": 70},
                    ]
                },
            ),
            minv=0,
            maxv=100,
        )
    )
    y += 7
    panels.append(
        ts(
            "Training readiness (morning)",
            y,
            7,
            [target(flux("garmin_readiness", ["score"]))],
            rename(
                {"score": "Readiness"},
                None,
                {
                    "score": [
                        {"id": "color", "value": {"mode": "thresholds"}},
                        {
                            "id": "thresholds",
                            "value": steps((None, "red"), (25, "orange"), (50, "yellow"), (75, "green")),
                        },
                    ]
                },
            ),
            bars=True,
            minv=0,
            maxv=100,
        )
    )
    y += 7
    panels.append(
        ts(
            "Steps",
            y,
            7,
            [target(flux("garmin_daily", ["steps", "step_goal"]))],
            rename(
                {"steps": "Steps", "step_goal": "Goal"},
                {"steps": "#5794f2", "step_goal": "#8e8e8e"},
                {
                    "step_goal": [
                        {"id": "custom.drawStyle", "value": "line"},
                        {"id": "custom.fillOpacity", "value": 0},
                        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}},
                    ]
                },
            ),
            unit="short",
            bars=True,
            minv=0,
        )
    )
    y += 7
    panels.append(
        ts(
            "SpO2, respiration, VO2 max",
            y,
            7,
            [target(flux("garmin_daily", ["spo2_avg", "resp_waking_avg", "vo2max"]))],
            rename(
                {"spo2_avg": "SpO2 avg (%)", "resp_waking_avg": "Respiration (brpm)", "vo2max": "VO2 max"},
                {"spo2_avg": "#5794f2", "resp_waking_avg": "#b877d9", "vo2max": "#73bf69"},
                {"spo2_avg": [{"id": "custom.axisPlacement", "value": "right"}]},
            ),
        )
    )
    y += 7
    act_q = (
        f'from(bucket: "{BUCKET}")\n'
        "  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n"
        '  |> filter(fn: (r) => r._measurement == "garmin_activity")\n'
        '  |> filter(fn: (r) => r._field == "name" or r._field == "distance_m" or r._field == "duration_s" or '
        'r._field == "avg_hr" or r._field == "training_load" or r._field == "aerobic_te")\n'
        '  |> pivot(rowKey: ["_time", "type"], columnKey: ["_field"], valueColumn: "_value")\n'
        "  |> group()\n"
        "  |> map(fn: (r) => ({_time: r._time, type: r.type, name: r.name,\n"
        "      km: if exists r.distance_m then r.distance_m / 1000.0 else 0.0,\n"
        "      min: if exists r.duration_s then r.duration_s / 60.0 else 0.0,\n"
        "      avg_hr: r.avg_hr, load: r.training_load, aerobic_te: r.aerobic_te}))\n"
        '  |> sort(columns: ["_time"], desc: true)\n'
        "  |> limit(n: 30)\n"
    )
    panels.append(
        {
            "id": nid(),
            "type": "table",
            "title": "Recent activities",
            "datasource": DS,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 10},
            "targets": [target(act_q)],
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
            "fieldConfig": {
                "defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}},
                "overrides": [
                    {
                        "matcher": {"id": "byName", "options": "_time"},
                        "properties": [
                            {"id": "displayName", "value": "When"},
                            {"id": "unit", "value": "dateTimeAsLocalNoDateIfToday"},
                        ],
                    },
                    {"matcher": {"id": "byName", "options": "km"}, "properties": [{"id": "decimals", "value": 2}]},
                    {"matcher": {"id": "byName", "options": "min"}, "properties": [{"id": "decimals", "value": 0}]},
                    {"matcher": {"id": "byName", "options": "load"}, "properties": [{"id": "decimals", "value": 0}]},
                    {
                        "matcher": {"id": "byName", "options": "aerobic_te"},
                        "properties": [{"id": "displayName", "value": "Aerobic TE"}, {"id": "decimals", "value": 1}],
                    },
                ],
            },
        }
    )
    return {
        "uid": "garmin-health",
        "title": "Garmin health",
        "tags": ["garmin", "health"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "editable": True,
        "time": {"from": "now-30d", "to": "now"},
        "refresh": "1h",
        "timepicker": {"refresh_intervals": ["15m", "1h", "6h"]},
        "panels": panels,
        "templating": {"list": []},
        "annotations": {"list": []},
        "description": "Garmin health data synced by garmin-health (InfluxDB bucket garmin).",
    }


if __name__ == "__main__":
    out = Path(__file__).parent / "dashboards" / "garmin-health.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(build(), indent=1) + "\n")
    print(f"wrote {out}")
