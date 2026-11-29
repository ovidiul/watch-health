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

from .config import setting

log = logging.getLogger("watch_health.notify")


def enabled() -> bool:
    return bool(setting("WATCH_HEALTH_NOTIFY_URL"))


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\-.=+/]{24,}")


def redact(text: str) -> str:
    """Belt and braces: messages may carry an upstream error string. Strip anything that
    looks like an email address or a token before it leaves the machine."""
    return _LONG_TOKEN.sub("[redacted]", _EMAIL.sub("[email]", text))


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
