"""One-time Garmin login page.

Binds to 127.0.0.1 by default. Binding to another address (a LAN or VPN IP) is
allowed with a warning; 0.0.0.0 needs WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST=1 (for containers
whose port is published on the host's loopback only). Flow, shown as a status panel on
every page: password checked -> code sent -> code verified -> tokens saved -> first sync
(day N of 30) -> done. GET always shows the current state; a reload never restarts the
login or resends a code, and a second password submit while a code is pending is ignored.

The password lives only in the handler's locals and is dropped right after Garmin has
seen it. The pending MFA login (SSO session cookies, not the password) is kept in
``pending_mfa.json`` (0600) for up to 30 minutes, so a service restart doesn't make the
owner start over. After success the page stays up read-only for an hour, then exits.
Final outcomes can be pushed to your phone: set WATCH_HEALTH_NOTIFY_URL (see notify.py).
"""

from __future__ import annotations

import html
import json
import logging
import os
import secrets
import socket
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import notify as notify_mod
from .auth import PendingLogin
from .config import (
    Paths,
    allow_any_host,
    atomic_write_text,
    is_logged_in,
    is_loopback,
    local_tz,
    login_host,
    login_port,
    paths,
    setting,
)

log = logging.getLogger("watch_health.web_login")

MAX_MFA_TRIES = 3
MAX_BODY = 4096
PENDING_TTL = 30 * 60  # a pending code login older than this is dropped
LINGER_AFTER_DONE = 3600  # keep the read-only status page this long after success
DEFAULT_DASHBOARD_URL = "http://localhost:3000/d/watch-health/watch-health"


def dashboard_url() -> str | None:
    """Dashboard URL from WATCH_HEALTH_DASHBOARD_URL, or None if its scheme isn't http(s)."""
    url = setting("WATCH_HEALTH_DASHBOARD_URL", DEFAULT_DASHBOARD_URL)
    return url if urlsplit(url).scheme.lower() in ("http", "https") else None


def tz_label() -> str:
    return datetime.now(local_tz()).strftime("%Z") or "server time"


def hhmm(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, local_tz()).strftime("%H:%M") if ts else ""


def mask_email(email: str) -> str:
    user, _, domain = email.partition("@")
    if not domain:
        return "your email"
    return f"{user[:1]}{'*' * max(2, len(user) - 1)}@{domain}"


def notify(title: str, text: str, prio: str = "high") -> None:
    """Optional push (WATCH_HEALTH_NOTIFY_URL); never lets a notification problem break the login."""
    notify_mod.send(title, text, prio)


# --------------------------------------------------------------------------- status

STEPS = [
    ("password", "Password checked"),
    ("code_sent", "Code sent"),
    ("code_ok", "Code verified"),
    ("tokens", "Tokens saved"),
    ("sync", "First sync"),
    ("done", "Done"),
]


class Status:
    """What the page shows. phase: idle | mfa | syncing | done | error."""

    def __init__(self) -> None:
        self.phase = "idle"
        self.steps: dict[str, dict[str, Any]] = {}
        self.error: str | None = None
        self.notice: str | None = None
        self.masked_email: str | None = None
        self.method: str | None = None
        self.code_sent_at: float | None = None
        self.mfa_tries = 0
        self.sync_progress: tuple[int, int] | None = None
        self.sync_result: dict[str, Any] | None = None
        self.done_at: float | None = None

    def mark(self, key: str, state: str = "done", detail: str = "", at: float | None = None) -> None:
        self.steps[key] = {"state": state, "at": at or time.time(), "detail": detail}

    def to_json(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "steps": [{"key": k, "label": label, **self.steps.get(k, {"state": "todo"})} for k, label in STEPS],
            "error": self.error,
            "code_sent_at": hhmm(self.code_sent_at),
            "mfa_tries_left": MAX_MFA_TRIES - self.mfa_tries if self.phase == "mfa" else None,
            "sync_progress": self.sync_progress,
            "dashboard": dashboard_url() if self.phase == "done" else None,
        }


# --------------------------------------------------------------------------- HTML

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="same-origin">{refresh}
<title>Garmin login · watch-health</title>
<style>
 :root {{ color-scheme: light dark; }}
 body {{ font: 17px/1.45 -apple-system, system-ui, sans-serif; max-width: 28rem; margin: 1.2rem auto; padding: 0 1rem; overflow-wrap: anywhere; }}
 h1 {{ font-size: 1.25rem; margin: .2rem 0 .8rem; }}
 ol.steps {{ list-style: none; padding: .6rem .8rem; margin: 0 0 1rem; border-radius: 10px; background: #8881; }}
 ol.steps li {{ padding: .25rem 0; display: flex; gap: .5rem; }}
 ol.steps .i {{ width: 1.4rem; flex: none; text-align: center; }}
 ol.steps .t {{ margin-left: auto; color: #888; font-variant-numeric: tabular-nums; }}
 ol.steps .todo {{ color: #888; }}
 ol.steps .d {{ display: block; font-size: .9rem; color: #888; }}
 label {{ display: block; margin-top: 1rem; font-weight: 600; }}
 input {{ width: 100%; box-sizing: border-box; font-size: 1.15rem; padding: .7rem; margin-top: .3rem; border-radius: 8px; border: 1px solid #8888; }}
 button {{ margin-top: 1.2rem; width: 100%; min-height: 48px; font-size: 1.1rem; padding: .75rem; border-radius: 8px; border: 0; background: #0a66c2; color: #fff; }}
 .msg {{ padding: .7rem .9rem; border-radius: 8px; background: #8882; margin-top: .8rem; }}
 .err {{ background: #d333; }}
 .ok {{ background: #2a24; }}
 a.big {{ display: block; text-align: center; padding: .8rem; border-radius: 8px; background: #2a2; color: #fff; text-decoration: none; margin-top: 1rem; }}
 small {{ color: #888; }}
 form.inline {{ margin-top: 1rem; }}
 button.link {{ all: unset; color: #0a66c2; text-decoration: underline; cursor: pointer; }}
</style></head><body>
<h1>Connect your Garmin account</h1>
{steps}
{body}
<p><small>The password is used once to get tokens and is never stored.
Times are {tz}.</small></p>
</body></html>"""

LOGIN_FORM = """{msg}
<form method="post" action="/login" autocomplete="on">
 <input type="hidden" name="csrf" value="{csrf}">
 <label for="e">Garmin email</label>
 <input id="e" name="email" type="email" autocomplete="username" required autofocus>
 <label for="p">Password</label>
 <input id="p" name="password" type="password" autocomplete="current-password" required>
 <button type="submit">Sign in</button>
</form>"""

MFA_FORM = """{msg}
<form method="post" action="/mfa" autocomplete="off">
 <input type="hidden" name="csrf" value="{csrf}">
 <label for="c">Verification code</label>
 <input id="c" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]*" required autofocus>
 <button type="submit">Verify code</button>
</form>
<form method="post" action="/restart" class="inline">
 <input type="hidden" name="csrf" value="{csrf}">
 <small>No code after a few minutes? Check spam, then
 <button type="submit" class="link">start over</button>
 (that sends a new code; the old one stops working).</small>
</form>"""

ICONS = {"done": "✅", "active": "⏳", "error": "❌", "todo": "○"}


COOKIE = "wh_login"
MAX_CONNECTIONS = 16  # concurrent connections; more are closed at once (slowloris / flood)


class LoginServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        addr: tuple[str, int],
        p: Paths,
        sync_fn: Callable[[Callable[[int, int, str], None]], dict[str, Any]] | None = None,
        notify_fn: Callable[[str, str], None] | None = None,
        linger_s: float = LINGER_AFTER_DONE,
    ) -> None:
        self.address_family = socket.AF_INET6 if ":" in addr[0] else socket.AF_INET
        super().__init__(addr, Handler)
        self.p = p
        self.csrf = secrets.token_urlsafe(24)
        # One-time secret for this run (Jupyter-style): only someone holding the printed URL can use
        # the page, so other people on the same LAN/VPN can't cancel a login, burn MFA tries or
        # sign in with their own account.
        self.access_key = secrets.token_urlsafe(32)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.allowed_hosts = allowed_hosts(addr[0])
        self.pending: PendingLogin | None = None
        self.pending_file = p.home / "pending_mfa.json"
        self.status = Status()
        self.backoff = Backoff(p.home / "login_failures.json")
        self.lock = threading.Lock()
        self.done = threading.Event()  # login succeeded (tokens saved)
        self.finished = threading.Event()  # everything done, incl. first sync
        self.sync_fn = sync_fn
        self.notify_fn = notify_fn or notify
        self.linger_s = linger_s
        self.worker: threading.Thread | None = None
        self._restore_pending()

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)  # over the cap: drop it
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def url_path(self, host: str) -> str:
        return f"/?k={self.access_key}"

    # ---- pending MFA persistence (no password in here: SSO cookies + request context)
    def save_pending(self) -> None:
        if self.pending is None:
            return
        st = self.status
        data = {
            "state": self.pending.client_state,
            "masked_email": st.masked_email,
            "method": st.method,
            "code_sent_at": st.code_sent_at,
            "mfa_tries": st.mfa_tries,
        }
        tmp = self.pending_file.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)  # never write through something someone else put there
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.pending_file)

    def drop_pending(self) -> None:
        if self.pending is not None:
            self.pending.discard()
        self.pending = None
        self.pending_file.unlink(missing_ok=True)

    def _restore_pending(self) -> None:
        try:
            data = json.loads(self.pending_file.read_text())
        except (OSError, ValueError):
            return
        sent = float(data.get("code_sent_at") or 0)
        if not data.get("state") or time.time() - sent > PENDING_TTL:
            self.pending_file.unlink(missing_ok=True)
            return
        self.pending = PendingLogin.from_state(data["state"], self.p)
        st = self.status
        st.phase, st.masked_email, st.method = "mfa", data.get("masked_email"), data.get("method")
        st.code_sent_at, st.mfa_tries = sent, int(data.get("mfa_tries") or 0)
        st.mark("password", at=sent)
        st.mark("code_sent", detail=self.code_where(), at=sent)
        log.info("restored a pending code login from %s", hhmm(sent))

    def code_where(self) -> str:
        m = (self.status.method or "").lower()
        if m == "sms":
            return "sent a code by text message"
        if m in ("totp", "app"):
            return "wants the code from your authenticator app"
        return f"emailed a code to {self.status.masked_email or 'your email'}"

    # ---- after the code: tokens are saved, run the first sync in the background
    def start_success(self) -> None:
        st = self.status
        if "code_sent" in st.steps:
            st.mark("code_ok")
        st.mark("tokens")
        st.phase, st.error, st.notice = "syncing", None, None
        self.drop_pending()
        self.backoff.reset()
        self.done.set()
        self.worker = threading.Thread(target=self._after_login, daemon=True)
        self.worker.start()

    def _after_login(self) -> None:
        st = self.status
        st.mark("sync", "active", "starting")
        result: dict[str, Any] = {"status": "skipped"}
        if self.sync_fn:

            def progress(i: int, n: int, day: str) -> None:
                st.sync_progress = (i, n)
                st.steps["sync"]["detail"] = f"day {i} of {n} ({day})"

            try:
                result = self.sync_fn(progress) or {}
            except Exception as e:  # noqa: BLE001
                result = {"status": "error", "message": describe_error(e)}
        st.sync_result = result
        n = st.sync_progress[1] if st.sync_progress else 0
        if result.get("status") in ("ok", "skipped"):
            errs = result.get("errors") or 0
            st.mark("sync", detail=f"{n} days stored" + (f"; {errs} items failed, retried hourly" if errs else ""))
            st.mark("done")
            dash = dashboard_url()
            suffix = f" Dashboard: {dash}" if dash else ""
            self.notify_fn("Garmin connected ✅", f"Logged in and synced {n} days.{suffix}")
        else:
            msg = result.get("message") or result.get("status")
            st.mark("sync", "error", str(msg))
            st.mark("done", detail="login is saved; the hourly sync keeps trying")
            self.notify_fn(
                "Garmin: signed in, first sync failed", f"Tokens are saved and the hourly sync will retry. Error: {msg}"
            )
        st.phase = "done"
        st.done_at = time.time()
        self.finished.set()
        log.info("first sync finished: %s", result.get("status"))


class Handler(BaseHTTPRequestHandler):
    server: LoginServer
    server_version = "watch-health-login"
    sys_version = ""
    timeout = 10  # seconds per socket read/write: a slow client can't hold a thread forever

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401
        log.info("%s %s", self.client_address[0], fmt % args)

    # ---- rendering
    def _steps_html(self) -> str:
        st = self.server.status
        items = []
        for key, label in STEPS:
            s = st.steps.get(key)
            state = s["state"] if s else "todo"
            if key == "code_sent" and st.method:
                label = f"Code sent ({'text message' if st.method.lower() == 'sms' else st.method.lower()})"
            detail = html.escape(s.get("detail", "")) if s else ""
            d = f"<span class=d>{detail}</span>" if detail else ""
            items.append(
                f'<li class="{state}"><span class="i">{ICONS[state]}</span>'
                f'<span>{html.escape(label)}{d}</span><span class="t">{hhmm(s["at"]) if s else ""}</span></li>'
            )
        return f'<ol class="steps">{"".join(items)}</ol>'

    def _page(self) -> tuple[str, str]:
        """(body, refresh-meta) for the current state."""
        s = self.server
        st = s.status
        if st.phase == "mfa" and s.pending is not None:
            left = MAX_MFA_TRIES - st.mfa_tries
            lines = [
                f"Password accepted. Garmin {s.code_where()} at {hhmm(st.code_sent_at)} ({tz_label()}). "
                "Enter the newest one."
            ]
            if st.notice:
                lines.append(st.notice)
            msg = '<div class="msg ok">' + "<br>".join(html.escape(x) for x in lines) + "</div>"
            if st.error:
                msg += (
                    f'<div class="msg err">{html.escape(st.error)} {left} {"try" if left == 1 else "tries"} left.</div>'
                )
            return MFA_FORM.format(msg=msg, csrf=s.csrf), ""
        if st.phase == "syncing":
            prog = st.sync_progress
            txt = f"Fetching your data: day {prog[0]} of {prog[1]}." if prog else "Starting the first sync…"
            return (
                f'<div class="msg ok">Signed in. {html.escape(txt)} This page refreshes by itself.</div>',
                '\n<meta http-equiv="refresh" content="5">',
            )
        if st.phase == "done":
            ok = (st.sync_result or {}).get("status") in ("ok", "skipped")
            text = (
                "All done. Garmin data now syncs every hour."
                if ok
                else "You're signed in, but the first sync failed. Nothing to do: it retries every hour."
            )
            dash = dashboard_url()
            link = (
                f'<a class="big" href="{html.escape(dash, quote=True)}">Open the Watch health dashboard</a>'
                if dash
                else ""
            )
            return (
                f'<div class="msg {"ok" if ok else "err"}">{html.escape(text)}</div>'
                f"{link}"
                "<p><small>This page closes itself in an hour.</small></p>",
                "",
            )
        msg = f'<div class="msg err">{html.escape(st.error)}</div>' if st.error else ""
        wait = s.backoff.wait_seconds()
        if wait > 0:
            msg += f'<div class="msg err">{html.escape(s.backoff.blocked_message(wait))}</div>'
        return LOGIN_FORM.format(msg=msg, csrf=s.csrf), ""

    def _send(self, status: int = 200) -> None:
        body, refresh = self._page()
        data = PAGE.format(body=body, steps=self._steps_html(), refresh=refresh, tz=html.escape(tz_label())).encode()
        self._raw(status, "text/html; charset=utf-8", data)

    def _raw(self, status: int, ctype: str, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self._security_headers()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        )

    def _redirect_home(self, cookie: str | None = None) -> None:
        # Post/Redirect/Get: reloading the result page re-sends nothing.
        self.send_response(303)
        self._security_headers()
        if cookie:
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; HttpOnly; SameSite=Strict; Path=/")
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _form(self) -> dict[str, str] | None:
        """The urlencoded body, or None after answering 400/411/413 for a bad length."""
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._plain(411, "Content-Length required")
            return None
        try:
            n = int(raw_len)
        except ValueError:
            n = -1
        if n < 0:
            self._plain(400, "bad Content-Length")
            return None
        if n > MAX_BODY:
            self._plain(413, "request too large")
            return None
        raw = self.rfile.read(n).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    def _plain(self, status: int, text: str) -> None:
        self.close_connection = True
        self._raw(status, "text/plain; charset=utf-8", (text + "\n").encode())

    def _host_ok(self) -> bool:
        """DNS-rebinding guard: only answer to the names this page is meant to be reached by."""
        host = host_only(self.headers.get("Host", ""))
        if host in self.server.allowed_hosts:
            return True
        log.warning("rejected request with Host %r", host[:100])
        self._plain(421, "Unexpected Host header. Open the page by the address it printed at start.")
        return False

    def _origin_ok(self, csrf_ok: bool) -> bool:
        """POSTs must come from this page itself (Origin, else Referer, when the browser sends
        one). Checked after the access cookie and the CSRF token: an opaque `Origin: null`
        (Chrome on Android sends it for same-origin form POSTs under some referrer policies)
        is accepted only with a valid CSRF token. A real foreign origin never is."""
        origin = self.headers.get("Origin") or self.headers.get("Referer")
        if origin is None:
            return True  # no browser context to check; the CSRF token still applies
        if origin == "null" and csrf_ok:
            return True
        if origin != "null" and host_only(urlsplit(origin).netloc) in self.server.allowed_hosts:
            return True
        log.warning("rejected POST from origin %r", origin[:100])
        self._plain(403, "Cross-origin request refused.")
        return False

    def _key_ok(self) -> bool:
        """Every route needs the run's secret: as ?k= once (then a cookie), or the cookie."""
        key = self.server.access_key
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except CookieError:
            pass
        morsel = jar.get(COOKIE)
        if morsel is not None and secrets.compare_digest(morsel.value, key):
            return True
        given = parse_qs(urlsplit(self.path).query).get("k", [""])[0]
        if given and secrets.compare_digest(given, key) and self.command == "GET":
            self._redirect_home(cookie=key)  # swap the URL secret for a cookie; drops it from history
            return False
        self._plain(403, "This page needs the link printed when it started (it ends in /?k=...).")
        return False

    # ---- routes
    def do_GET(self) -> None:
        if not self._host_ok() or not self._key_ok():
            return
        s = self.server
        self.path = urlsplit(self.path).path
        if self.path == "/status":
            self._raw(200, "application/json", json.dumps(s.status.to_json()).encode())
            return
        if self.path == "/restart":  # only POST restarts; an old link just shows the page
            self._redirect_home()
            return
        if self.path not in ("/", "/login", "/mfa"):
            self.send_error(404)
            return
        self._send()

    def do_POST(self) -> None:
        if not self._host_ok() or not self._key_ok():
            return
        s = self.server
        self.path = urlsplit(self.path).path
        if self.path not in ("/login", "/mfa", "/restart"):
            self.send_error(404)
            return
        form = self._form()
        if form is None:
            return
        csrf_ok = secrets.compare_digest(form.get("csrf", ""), s.csrf)
        if not self._origin_ok(csrf_ok):
            form.clear()
            return
        if csrf_ok:
            with s.lock:
                if self.path == "/login":
                    self._do_login(form)
                elif self.path == "/mfa":
                    self._do_mfa(form)
                elif s.status.phase in ("mfa", "idle", "error"):
                    s.drop_pending()
                    s.status = Status()
        form.clear()
        self._redirect_home()  # a stale page (e.g. after a restart) just shows the current state

    def _do_login(self, form: dict[str, str]) -> None:
        s = self.server
        st = s.status
        email = form.pop("email", "").strip()
        password = form.pop("password", "")
        if st.phase not in ("idle", "error"):
            # Code pending, syncing or done: ignore the password (double submit or an old tab).
            if st.phase == "mfa":
                st.notice = "You sent the password again; that was ignored. The code already sent still works."
            return
        if s.backoff.wait_seconds() > 0:
            return
        if not email or not password:
            st.error = "Email and password are both needed."
            return
        s.status = st = Status()
        pending = PendingLogin(s.p)
        try:
            needs_mfa = pending.start(email, password)
        except Exception as e:  # noqa: BLE001
            detail = describe_error(e, email, password)
            n = s.backoff.record_failure()
            log.warning("login attempt failed (%d in 24h): %s", n, detail)
            st.phase = "error"
            st.mark("password", "error", detail)
            st.error = friendly_error(e)
            wait = s.backoff.wait_seconds()
            if wait > 0:
                st.error += f" You can try again at {hhmm(time.time() + wait)}."
            s.notify_fn("Garmin login needs you", f"{st.error} ({detail})")
            return
        finally:
            password = ""  # noqa: F841  drop our reference right away
        st.masked_email = mask_email(email)
        st.mark("password")
        if needs_mfa:
            s.pending = pending
            st.phase = "mfa"
            st.method = pending.mfa_method or "email"
            st.code_sent_at = time.time()
            st.mark("code_sent", detail=s.code_where())
            s.save_pending()
            log.info("login needs MFA (method: %s)", st.method)
        else:
            s.start_success()

    def _do_mfa(self, form: dict[str, str]) -> None:
        s = self.server
        st = s.status
        if st.phase != "mfa" or s.pending is None:
            return
        code = "".join(ch for ch in form.get("code", "") if ch.isdigit())
        if not code:
            st.error = "Type the digits from Garmin's message."
            return
        try:
            s.pending.finish(code)
        except Exception as e:  # noqa: BLE001
            st.mfa_tries += 1
            detail = describe_error(e, code)
            log.warning("MFA code attempt %d failed: %s", st.mfa_tries, detail)
            if st.mfa_tries < MAX_MFA_TRIES:
                # garminconnect keeps the pending SSO session after a wrong code.
                st.error = "Garmin didn't accept that code. Use the newest message and type all the digits."
                s.save_pending()
                return
            s.drop_pending()
            s.backoff.record_failure()
            st.phase = "error"
            st.mark("code_ok", "error", detail)
            st.error = (
                f"Garmin rejected the code {MAX_MFA_TRIES} times, so this login was cancelled. "
                "Sign in again to get a new code."
            )
            wait = s.backoff.wait_seconds()
            if wait > 0:
                st.error += f" You can try again at {hhmm(time.time() + wait)}."
            s.notify_fn("Garmin login needs you", st.error)
            return
        log.info("login succeeded; tokens saved")
        s.start_success()


def friendly_error(e: Exception) -> str:
    name = type(e).__name__
    if "TooManyRequests" in name:
        return "Garmin is rate-limiting logins from here right now."
    if "Authentication" in name:
        return (
            "Garmin rejected the email or password. Check them exactly as on connect.garmin.com "
            "(if you normally use Apple/Google sign-in, Garmin may have no password set)."
        )
    return "Could not reach Garmin or the login failed."


def describe_error(e: BaseException, *secrets_: str) -> str:
    """Exception class + message with any credential text removed, for logs and the page."""
    text = " ".join(str(e).split())
    for s in secrets_:
        if s and len(s) >= 3:
            text = text.replace(s, "[redacted]")
    # garminconnect's 401 help text is a long bullet list; keep the headline and the
    # original error it wraps.
    if " Possible causes" in text:
        head, _, rest = text.partition(" Possible causes")
        orig = rest.partition("Original error:")[2].strip()
        text = f"{head} {orig}".strip()
    return f"{type(e).__name__}: {text[:300]}" if text else type(e).__name__


class Backoff:
    """Failed sign-ins, persisted so a restart doesn't reset them. After the n-th failure
    within 24 h the page waits 1, 2, 4, 8, then 15 minutes; after MAX_PER_DAY it stops."""

    MAX_PER_DAY = 8
    WINDOW = 24 * 3600

    def __init__(self, path) -> None:
        self.path = path

    def _load(self) -> list[float]:
        try:
            data = json.loads(self.path.read_text())
            return [float(x) for x in data.get("failures", [])]
        except (OSError, ValueError, AttributeError):
            return []

    def _recent(self, now: float | None = None) -> list[float]:
        now = time.time() if now is None else now
        return [t for t in self._load() if now - t < self.WINDOW]

    def record_failure(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        recent = self._recent(now) + [now]
        atomic_write_text(Path(self.path), json.dumps({"failures": recent}))
        return len(recent)

    def reset(self) -> None:
        self.path.unlink(missing_ok=True)

    def wait_seconds(self, now: float | None = None) -> float:
        now = time.time() if now is None else now
        recent = self._recent(now)
        if not recent:
            return 0.0
        if len(recent) >= self.MAX_PER_DAY:
            return max(0.0, min(recent) + self.WINDOW - now)
        delay = min(900.0, 60.0 * 2 ** (len(recent) - 1))
        return max(0.0, max(recent) + delay - now)

    def blocked_message(self, wait: float) -> str:
        return (
            f"To avoid locking your Garmin account, the next try is allowed at "
            f"{hhmm(time.time() + wait)} (reload the page then)."
        )


def host_only(netloc: str) -> str:
    """'Example.org:8795' -> 'example.org'; '[::1]:8795' -> '::1'."""
    netloc = netloc.strip().lower()
    if netloc.startswith("["):
        return netloc[1 : netloc.find("]")] if "]" in netloc else netloc
    return netloc.rsplit(":", 1)[0] if netloc.count(":") == 1 else netloc


def allowed_hosts(bound: str) -> set[str]:
    """Host names the page answers to: loopback names, the bound address (unless it's a
    wildcard), and WATCH_HEALTH_LOGIN_ALLOWED_HOSTS (comma-separated, e.g. a VPN hostname)."""
    hosts = {"localhost", "127.0.0.1", "::1"}
    if bound not in ("0.0.0.0", "::", ""):  # noqa: S104
        hosts.add(bound.lower())
    hosts |= {h.strip().lower() for h in setting("WATCH_HEALTH_LOGIN_ALLOWED_HOSTS").split(",") if h.strip()}
    return hosts


def read_or_set_deadline(p: Paths, hours: float = 24.0) -> float:
    f = p.login_deadline_file
    try:
        return float(f.read_text().strip())
    except (OSError, ValueError):
        deadline = float(round(time.time() + hours * 3600))
        atomic_write_text(f, f"{deadline:.0f}\n")
        return deadline


def check_host(host: str) -> None:
    """Loopback is the default. Anything else is your choice; 0.0.0.0 needs an explicit opt-in."""
    if host in ("0.0.0.0", "::", ""):  # noqa: S104  this is the guard
        if not allow_any_host():
            raise ValueError(
                "refusing to bind the login page to all interfaces; use 127.0.0.1, a specific "
                "LAN/VPN address, or set WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST=1 inside a container"
            )
        log.warning(
            "login page bound to all interfaces (WATCH_HEALTH_LOGIN_ALLOW_ANY_HOST=1); "
            "make sure the port is only published on loopback or a private network"
        )
    elif not is_loopback(host):
        log.warning(
            "login page bound to %s: anyone who can reach that address can see it. "
            "Plain HTTP, so use it only on a network you trust (e.g. a VPN such as Tailscale).",
            host,
        )


def serve(
    host: str | None = None,
    port: int | None = None,
    hours: float = 24.0,
    p: Paths | None = None,
    sync_fn=None,
    linger_s: float = LINGER_AFTER_DONE,
) -> int:
    """Run until login + first sync are done (then linger read-only), or the deadline
    passes. Exit code 0 = finished/not needed, 1 = could not start."""
    p = p or paths()
    p.ensure()
    host = login_host() if host is None else host
    port = login_port() if port is None else port
    check_host(host)
    if is_logged_in(p):
        log.info("already logged in; login page not needed")
        return 0
    deadline = read_or_set_deadline(p, hours)
    if time.time() >= deadline:
        # An earlier page timed out. Starting it again by hand is a clear "I want to log in".
        p.login_deadline_file.unlink(missing_ok=True)
        deadline = read_or_set_deadline(p, hours)
        log.info("the previous login window had expired; opened a fresh %.0f h window", hours)
    try:
        srv = LoginServer((host, port), p, sync_fn=sync_fn, linger_s=linger_s)
    except OSError as e:
        log.error("cannot bind %s:%d (%s); is that address up and the port free?", host, port, e)
        return 1
    shown = "localhost" if host in ("0.0.0.0", "::") else host  # noqa: S104
    if ":" in shown:
        shown = f"[{shown}]"
    url = f"http://{shown}:{srv.server_address[1]}{srv.url_path(shown)}"
    log.info("login page on http://%s:%d/ until %s", shown, srv.server_address[1], hhmm(deadline))  # no key in logs
    print(
        f"\nOpen {url} to sign in to Garmin "
        f"(open until {hhmm(deadline)} {tz_label()}; closes itself after a successful login).\n",
        file=sys.stderr,
        flush=True,
    )

    def watchdog() -> None:
        while True:
            st = srv.status
            if srv.finished.is_set() and st.done_at and time.time() - st.done_at >= srv.linger_s:
                log.info("status page lingered %ds after success; shutting down", srv.linger_s)
                break
            if not srv.done.is_set() and time.time() >= deadline:
                log.info("deadline reached; shutting the login page down")
                srv.drop_pending()
                break
            time.sleep(5)
        srv.shutdown()

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        srv.serve_forever(poll_interval=1)
    finally:
        srv.server_close()
    if srv.done.is_set():
        p.login_deadline_file.unlink(missing_ok=True)
    return 0
