"""Optional push notifications. Off unless WATCH_HEALTH_NOTIFY_URL is set.

WATCH_HEALTH_NOTIFY_URL     an ntfy topic URL (https://ntfy.sh/<a-long-random-topic>, or your own
                      ntfy server) or any webhook that accepts a POST
WATCH_HEALTH_NOTIFY_FORMAT  "ntfy" (default: text body, Title/Priority headers) or "json"
                      ({"title": ..., "message": ..., "priority": ...})
WATCH_HEALTH_NOTIFY_TOKEN   optional; sent as "Authorization: Bearer <token>"

Messages never contain your password or health data: only login and sync outcomes.
A failure to notify is logged (by exception type) and otherwise ignored.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from .config import setting

log = logging.getLogger("watch_health.notify")


def enabled() -> bool:
    return bool(setting("WATCH_HEALTH_NOTIFY_URL"))


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-.=+/]{24,}")
_URL = re.compile(r"https?://[^\s<>\"'()]+")
_SENSITIVE_PARAM = re.compile(
    r"(?:^|[._-])(k|key|apikey|token|secret|pass(?:word|wd)?|pwd|auth|sig(?:nature)?|code|ticket|session|cookie|jwt|bearer)(?:$|[._-])"
    r"|token|secret|key|pass",
    re.IGNORECASE,
)


def _redact_plain(text: str) -> str:
    return _LONG_TOKEN.sub("[redacted]", _EMAIL.sub("[email]", text))


def _redact_url(raw: str) -> str:
    try:
        u = urlsplit(raw)
    except ValueError:
        return _redact_plain(raw)
    netloc = u.netloc
    if "@" in netloc:
        _, _, hostport = netloc.rpartition("@")
        netloc = f"[redacted]@{hostport}"
    path = "/".join(_redact_plain(seg) for seg in u.path.split("/"))
    query = u.query
    if query:
        parts = []
        for part in query.split("&"):
            if "=" in part:
                k, _, v = part.partition("=")
                if _SENSITIVE_PARAM.search(k) or len(v) >= 24 or _EMAIL.search(v) or _LONG_TOKEN.search(v):
                    parts.append(f"{k}=[redacted]")
                else:
                    parts.append(part)
            else:
                parts.append(_redact_plain(part))
        query = "&".join(parts)
    fragment = u.fragment
    if fragment and ("=" in fragment or len(fragment) >= 24 or _EMAIL.search(fragment) or _LONG_TOKEN.search(fragment)):
        fragment = "[redacted]"
    return urlunsplit((u.scheme, netloc, path, query, fragment))


def redact(text: str) -> str:
    """Belt and braces: messages may carry an upstream error string. Strip anything that
    looks like an email address or a token before it leaves the machine, while keeping clean
    http(s):// URLs (such as the dashboard link) intact."""
    out: list[str] = []
    pos = 0
    for m in _URL.finditer(text):
        out.append(_redact_plain(text[pos : m.start()]))
        raw = m.group(0)
        url = raw.rstrip(".,;:!?")
        trail = raw[len(url) :]
        out.append(_redact_url(url))
        out.append(trail)
        pos = m.end()
    out.append(_redact_plain(text[pos:]))
    return "".join(out)


def build_request(title: str, text: str, prio: str = "default") -> urllib.request.Request | None:
    url = setting("WATCH_HEALTH_NOTIFY_URL")
    title, text = redact(title), redact(text)
    if not url:
        return None
    if not url.startswith(("https://", "http://")):
        log.warning("WATCH_HEALTH_NOTIFY_URL must start with http:// or https://; not sending")
        return None
    headers = {"User-Agent": "watch-health"}
    token = setting("WATCH_HEALTH_NOTIFY_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if setting("WATCH_HEALTH_NOTIFY_FORMAT", "ntfy").lower() == "json":
        body = json.dumps({"title": title, "message": text, "priority": prio}).encode()
        headers["Content-Type"] = "application/json"
    else:
        body = text.encode()
        # HTTP headers are latin-1; ntfy accepts RFC 2047 for anything else.
        headers["Title"] = title if title.isascii() else "=?UTF-8?B?" + _b64(title) + "?="
        headers["Priority"] = prio
        headers["Content-Type"] = "text/plain; charset=utf-8"
    return urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310


def _b64(s: str) -> str:
    import base64

    return base64.b64encode(s.encode()).decode()


def send(title: str, text: str, prio: str = "default") -> bool:
    req = build_request(title, text, prio)
    if req is None:
        return False
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310  scheme checked above
            return 200 <= r.status < 300
    except Exception as e:  # noqa: BLE001
        log.warning("notification failed: %s", type(e).__name__)
        return False
