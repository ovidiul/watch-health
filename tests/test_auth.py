"""Drive the real garminconnect 0.3 client through its MFA path with the network
edges patched out: login(return_on_mfa=True) -> "needs_mfa" -> resume_login."""

import socket

import pytest
from garminconnect import Garmin, GarminConnectAuthenticationError
from garminconnect.client import sso

from garmin_health.auth import PendingLogin


@pytest.fixture
def offline(monkeypatch):
    def nonet(*a, **k):
        raise RuntimeError("network blocked in tests")

    monkeypatch.setattr(socket.socket, "connect", nonet)
    cls = type(Garmin().client)

    def fake_mobile(self, email, password):
        import requests

        self._mfa_method = "email"
        self._mfa_session = requests.Session()
        self._mfa_login_params = {}
        self._mfa_post_headers = {}
        self._mfa_service_url = self._ios_service_url
        self._mfa_flow = "ios"
        raise sso._MFARequired()

    codes = []

    def fake_complete(self, code):
        codes.append(code)
        if code != "123456":
            raise GarminConnectAuthenticationError("MFA verification failed")
        self.di_token = "header.eyJjbGllbnRfaWQiOiJ4In0.sig"
        self.di_refresh_token = "refresh"
        self.di_client_id = "x"

    monkeypatch.setattr(cls, "_mobile_login_cffi", fake_mobile)
    monkeypatch.setattr(cls, "_complete_mfa", fake_complete)
    monkeypatch.setattr(cls, "_verify_token", lambda self: True)
    monkeypatch.setattr(Garmin, "_load_profile_and_settings", lambda self: None)
    return codes


def test_mfa_flow_with_retry(home, offline):
    p = PendingLogin(home)
    assert p.start("a@b.c", "pw") is True
    assert p.mfa_method == "email"
    with pytest.raises(GarminConnectAuthenticationError):
        p.finish("000000")
    p.finish("123456")  # same pending login, no new password needed
    assert offline == ["000000", "123456"]
    assert home.token_file.exists()
    assert oct(home.token_file.stat().st_mode & 0o777) == "0o600"
    assert "pw" not in home.token_file.read_text()


def test_pending_state_restores_in_new_instance(home, offline):
    import json

    first = PendingLogin(home)
    assert first.start("a@b.c", "pw") is True
    saved = json.loads(json.dumps(first.client_state))  # what pending_mfa.json holds
    assert "pw" not in json.dumps(saved)
    restored = PendingLogin.from_state(saved, home)  # e.g. after a service restart
    with pytest.raises(GarminConnectAuthenticationError):
        restored.finish("111111")
    restored.finish("123456")
    assert home.token_file.exists()
