"""Garmin Connect login and token handling.

The password is never written anywhere. A successful login leaves only the OAuth
tokens that garminconnect stores in ``<home>/tokens/garmin_tokens.json`` (0600 in a
0700 directory); the library refreshes them on its own and writes them back.
"""

from __future__ import annotations

import os
from typing import Any

from garminconnect import Garmin

from .config import Paths, is_logged_in, paths


class NotLoggedIn(Exception):
    pass


def _harden(p: Paths) -> None:
    p.tokens_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(p.tokens_dir, 0o700)
    if p.token_file.exists():
        os.chmod(p.token_file, 0o600)


def client_from_tokens(p: Paths | None = None) -> Garmin:
    """A logged-in client from saved tokens. Raises NotLoggedIn if there are none."""
    p = p or paths()
    if not is_logged_in(p):
        raise NotLoggedIn(f"no tokens at {p.token_file}")
    g = Garmin()
    g.login(tokenstore=str(p.tokens_dir))
    _harden(p)
    return g


class PendingLogin:
    """A credential login that may stop halfway for an MFA code.

    ``start()`` returns True when MFA is needed; then call ``finish(code)``. The
    password is dropped as soon as Garmin has seen it.
    """

    def __init__(self, p: Paths | None = None) -> None:
        self.p = p or paths()
        self._garmin: Garmin | None = None
        self._state: Any = None
        self.mfa_method: str | None = None

    def start(self, email: str, password: str) -> bool:
        g = Garmin(email=email, password=password, return_on_mfa=True)
        try:
            status, state = g.login()
        finally:
            g.password = None
            del password
        self._garmin = g
        if status == "needs_mfa":
            self._state = state
            self.mfa_method = (state or {}).get("method") if isinstance(state, dict) else None
            return True
        # No MFA on this account: tokens are in memory, load the profile and save.
        g._load_profile_and_settings()
        self._save()
        return False

    @property
    def client_state(self) -> Any:
        """The pending MFA login (SSO session cookies): store as securely as a password."""
        return self._state

    @classmethod
    def from_state(cls, state: Any, p: Paths | None = None) -> PendingLogin:
        """Rebuild a login waiting for its MFA code, e.g. after a service restart.
        garminconnect's resume_login() restores the SSO session from ``state``."""
        obj = cls(p)
        obj._garmin = Garmin()
        obj._state = state
        obj.mfa_method = state.get("method") if isinstance(state, dict) else None
        return obj

    def finish(self, mfa_code: str) -> None:
        if self._garmin is None or self._state is None:
            raise RuntimeError("no login waiting for an MFA code")
        # On a wrong code garminconnect keeps its pending session, so this can be retried.
        self._garmin.resume_login(self._state, mfa_code.strip())
        self._state = None
        self._save()

    def _save(self) -> None:
        assert self._garmin is not None
        _harden(self.p)
        self._garmin.client.dump(str(self.p.tokens_dir))
        _harden(self.p)
        self._garmin = None

    def discard(self) -> None:
        self._garmin = None
        self._state = None


def display_name(p: Paths | None = None) -> str | None:
    try:
        return client_from_tokens(p).get_full_name()
    except Exception:
        return None
