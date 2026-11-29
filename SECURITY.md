# Security

## Reporting a problem

Please report vulnerabilities privately, either by email to **security@thinkovi.com** or through
GitHub's private vulnerability reporting ("Report a vulnerability" on the repository's Security tab).
Please don't open a public issue.
Expect a reply within a week. This is a hobby project maintained in spare time.

## What this tool holds

| Secret / data | Where | Protection |
|---|---|---|
| Garmin password | Nowhere on disk. It's held in memory only for the login request; our reference to it is dropped as soon as Garmin has seen it (Python can't guarantee the bytes are wiped from memory) | never logged, never written |
| Garmin OAuth tokens | `$WATCH_HEALTH_HOME/tokens/garmin_tokens.json` | file `0600`, directory `0700`. Whoever has this file can use your Garmin account until the tokens expire or you change your password |
| Pending MFA login (Garmin SSO cookies, not the password) | `$WATCH_HEALTH_HOME/pending_mfa.json`, only while a web login waits for its code | `0600`, written via a fresh `O_EXCL`/`O_NOFOLLOW` temp file; dropped after 30 minutes or when the login ends |
| Your health data | `garmin.db`, `garmin.snapshot.db` (+ InfluxDB if enabled) | files `0600`, directory `0700` (`umask 077` for everything the tool writes) |
| Docker secrets (InfluxDB operator token and admin password, Grafana admin password) | `.secrets/` (created by `scripts/init-env.sh`) | directory `0700`; mounted into the containers that need them as files, never in environment variables |
| InfluxDB tokens used at runtime | Docker volumes `influx-sync-token` / `influx-grafana-token` | minted per install: **write-only** for the sync, **read-only** for Grafana, both for the one bucket. The operator token goes to neither |

Logs record exception types and sanitised messages, never payloads or credentials.
`describe_error()` removes the email, password and code from any error text before logging it;
notifications additionally redact anything that looks like an email address or a token.

## Threat model

**In scope (what the defaults defend against)**

- *Other people on your network.* The login page binds to `127.0.0.1` by default; Docker publishes
  every port on the host's loopback only. Binding elsewhere needs an explicit choice and logs a warning.
- *Other people who can reach the login page anyway* (shared LAN/VPN, other local users): every
  route needs a one-time secret printed at start (`/?k=<256-bit token>`), swapped on first use for
  an `HttpOnly; SameSite=Strict` cookie. Without it nobody can watch, cancel or drive a login.
- *Cross-site requests and DNS rebinding.* CSRF token on every form (including "start over"),
  Origin/Referer check on POSTs, a Host-header allowlist, strict Content-Length handling,
  `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `Cross-Origin-Opener-Policy: same-origin` and a CSP with `default-src 'none'; frame-ancestors 'none'; base-uri 'none'`.
- *Slow or flooding clients.* A 10-second socket timeout per request and at most 16 concurrent connections.
- *Locking your Garmin account.* Backoff after failed sign-ins (1, 2, 4, 8, 15 min; at most 8 per 24 h,
  shared by the terminal and web logins, persisted across restarts) and at most 3 MFA codes per sign-in.
- *An agent changing things.* The read commands and the MCP server open SQLite read-only, have no
  write paths and never contact Garmin. In Docker they run in the `mcp` service: no network,
  data volume mounted read-only, read-only root filesystem, all capabilities dropped,
  `no-new-privileges`. Over SSH, use the `agent` entrypoint as a forced command (README): the key
  can then run only read commands and `mcp`, even if the agent asks for something else.
- *Prompt injection via your own data.* Activity names and Garmin feedback are stripped of control
  characters and capped at 100 characters, and the MCP instructions tell the model to treat them as data.
- *Supply chain drift.* Locked dependencies (`uv.lock`, `uv sync --frozen`, upper bounds in
  `pyproject.toml`), Docker images and GitHub Actions pinned by digest/SHA, Dependabot with a
  7-day cooldown, actionlint and zizmor in CI.

**Out of scope (you have to handle these)**

- *Anyone with a shell as your user, or root, on the machine.* They can read the tokens and the
  database. Use full-disk encryption and keep the machine patched.
- *Plain HTTP on a non-loopback address.* If you bind the login page to a LAN IP, your password
  crosses that network unencrypted. Use loopback with an SSH tunnel, or a VPN that encrypts.
- *What you send to an AI provider.* Whatever an agent reads becomes part of the conversation and
  is processed by that provider under your account's terms.
- *Garmin's reaction.* Garmin's terms prohibit automated access. Your account could be
  rate-limited or suspended. The defaults keep traffic low, but the risk is yours.
- *Garmin's own security, and the `garminconnect` library.* Review dependency updates if this matters to you.
- *Backups.* `garmin.db` holds sensitive health data. Encrypt any backup of it.

## Hardening checklist

- [ ] Leave `WATCH_HEALTH_LOGIN_HOST` at `127.0.0.1` (SSH tunnel to reach it remotely).
- [ ] Remote agents: dedicated key, `from="<your laptop's address>",command="…/watch-health agent",restrict`
      in `authorized_keys`, `IdentitiesOnly=yes` on the client. Keep shell start-up files silent.
- [ ] systemd: the example units set `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`,
      `ProtectHome=read-only`, `ReadWritePaths=` the data dir and `UMask=0077`. They're fully enforced in
      system units (`User=you`); in user units some distros skip them silently (no unprivileged
      user namespaces), so check with `systemd-analyze security --user watch-health-sync`.
- [ ] Notifications: ntfy.sh is a third party and topics are readable by anyone who knows the name.
      Use a long random topic or your own ntfy server with a token.
- [ ] To log out everywhere, delete `tokens/` and change your Garmin password. That revokes the tokens.
