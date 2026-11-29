import json
from pathlib import Path

import pytest

FIX = Path(__file__).parent / "fixtures"


def load(name: str):
    return json.loads((FIX / f"{name}.json").read_text())


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("WATCH_HEALTH_HOME", str(tmp_path / "gh"))
    monkeypatch.setenv("WATCH_HEALTH_CONFIG", str(tmp_path / "no-config.env"))
    for k in (
        "INFLUX_URL",
        "INFLUX_ORG",
        "INFLUX_BUCKET",
        "INFLUX_TOKEN",
        "WATCH_HEALTH_NOTIFY_URL",
        "WATCH_HEALTH_TZ",
    ):
        monkeypatch.delenv(k, raising=False)
    from watch_health.config import paths

    p = paths()
    p.ensure()
    return p


class FakeGarmin:
    """Stands in for garminconnect.Garmin; serves fixtures, no network."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []

    def _serve(self, name, d):
        self.calls.append((name, d))
        if name in self.fail:
            raise RuntimeError("boom")
        data = load(name)
        # Re-date day payloads so each requested day gets its own row.
        text = json.dumps(data).replace("2026-11-27", d)
        return json.loads(text)

    def get_user_summary(self, d):
        return self._serve("user_summary", d)

    def get_sleep_data(self, d):
        return self._serve("sleep", d)

    def get_hrv_data(self, d):
        return self._serve("hrv", d)

    def get_body_battery(self, d):
        return self._serve("body_battery", d)

    def get_stress_data(self, d):
        return self._serve("stress", d)

    def get_training_readiness(self, d):
        return self._serve("training_readiness", d)

    def get_training_status(self, d):
        return self._serve("training_status", d)

    def get_max_metrics(self, d):
        return self._serve("max_metrics", d)

    def get_spo2_data(self, d):
        return self._serve("spo2", d)

    def get_respiration_data(self, d):
        return self._serve("respiration", d)

    def get_activities_by_date(self, a, b):
        self.calls.append(("activities", a, b))
        return load("activities")


@pytest.fixture
def fake_garmin():
    return FakeGarmin
