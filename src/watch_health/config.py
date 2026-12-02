"""Paths and settings.

Everything this tool writes lives outside the repo, under ``WATCH_HEALTH_HOME``
(default ``~/watch-health-data``). Settings come from the environment; a KEY=VALUE file
fills in anything the environment doesn't set. The file is ``$WATCH_HEALTH_CONFIG`` if
set, otherwise ``<WATCH_HEALTH_HOME>/config.env``. See ``.env.example`` for every key.
"""

from __future__ import annotations

import ipaddress
import os
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_HOME = Path.home() / "watch-health-data"
DEFAULT_LOGIN_PORT = 8795


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        out[k] = v.strip().strip('"').strip("'")
    return out


def config_file() -> Path:
    explicit = os.environ.get("WATCH_HEALTH_CONFIG")
    if explicit:
        return Path(explicit).expanduser()
    return Path(os.environ.get("WATCH_HEALTH_HOME", DEFAULT_HOME)).expanduser() / "config.env"


def load_config_file() -> None:
    """Copy keys from the config file into os.environ, without overriding the environment."""
    for k, v in _parse_env_file(config_file()).items():
        os.environ.setdefault(k, v)


def setting(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def local_tz() -> tzinfo:
    """The user's time zone: WATCH_HEALTH_TZ, else TZ, else the machine's. Garmin files each day
    under the watch's local date, so "today" must be computed in the user's zone, not the
    server's (a server in UTC is a day ahead of the US for part of every day)."""
    for name in (setting("WATCH_HEALTH_TZ"), setting("TZ").lstrip(":")):
        if name:
            try:
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError):
                pass
    return datetime.now().astimezone().tzinfo  # type: ignore[return-value]


def today() -> date:
    return datetime.now(local_tz()).date()


def login_host() -> str:
    """Address the web login page binds to. Loopback unless you choose otherwise."""
    return setting("WATCH_HEALTH_LOGIN_HOST", "127.0.0.1")


def login_port() -> int:
    return int(setting("WATCH_HEALTH_LOGIN_PORT", str(DEFAULT_LOGIN_PORT)))


def allow_any_host() -> bool:
    """Opt-in for binding the login page to 0.0.0.0 (e.g. inside a container whose port
    is published only on the host's loopback)."""
    return setting("WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST").lower() in ("1", "true", "yes")


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Paths:
    home: Path

    @property
    def db(self) -> Path:
        return self.home / "garmin.db"

    @property
    def snapshot(self) -> Path:
        """Consistent single-file copy of garmin.db, refreshed after every write, for readers that
        can only mount the data read-only (SQLite WAL needs a writable directory)."""
        return self.home / "garmin.snapshot.db"

    def writable(self) -> bool:
        return self.home.is_dir() and os.access(self.home, os.W_OK)

    @property
    def tokens_dir(self) -> Path:
        return self.home / "tokens"

    @property
    def token_file(self) -> Path:
        # garminconnect writes garmin_tokens.json inside the directory (0600, dir 0700).
        return self.tokens_dir / "garmin_tokens.json"

    @property
    def logs(self) -> Path:
        return self.home / "logs"

    @property
    def state_file(self) -> Path:
        return self.home / "sync_state.json"

    @property
    def login_deadline_file(self) -> Path:
        return self.home / "login_page_deadline"

    def check(self) -> None:
        """Refuse data directories that would make `chmod 0700` or our files land somewhere
        surprising: your home directory itself, /, or a symlink (it could point anywhere)."""
        home = self.home.expanduser().absolute()
        if home.is_symlink():
            raise ValueError(f"WATCH_HEALTH_HOME must not be a symlink: {home}")
        if home in (Path.home().absolute(), Path("/")):
            raise ValueError(f"WATCH_HEALTH_HOME must be a dedicated directory, not {home}")

    def ensure(self) -> None:
        self.check()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.home, 0o700)  # check() refused symlinks, so this can't follow one
        self.logs.mkdir(mode=0o700, exist_ok=True)


def paths() -> Paths:
    return Paths(Path(os.environ.get("WATCH_HEALTH_HOME", DEFAULT_HOME)).expanduser())


def is_logged_in(p: Paths | None = None) -> bool:
    p = p or paths()
    return p.token_file.is_file() and p.token_file.stat().st_size > 0


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write ``text`` to ``path`` (mode 0600) via a sibling temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        try:
            os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
