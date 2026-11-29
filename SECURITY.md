# Security

## Reporting a problem

Please report vulnerabilities privately to **SECURITY-CONTACT@example.com** (or use GitHub's
"Report a vulnerability" on the Security tab). Please don't open a public issue. Expect a reply within a week.
This is a hobby project maintained in spare time.

## What this tool holds

| Secret / data | Where | Protection |
|---|---|---|
| Garmin password | Nowhere. It exists only in memory during a login, and the reference is dropped right after Garmin sees it | never logged, never written to disk |
| Garmin OAuth tokens | `$GARMIN_HEALTH_HOME/tokens/garmin_tokens.json` | file `0600`, directory `0700`. Whoever has this file can read your Garmin account until the tokens expire or you change your password |
| Pending MFA login (Garmin SSO cookies, not the password) | `$GARMIN_HEALTH_HOME/pending_mfa.json`, only while a web login waits for its code | `0600`, dropped after 30 minutes or when the login ends |
| Your health data | `$GARMIN_HEALTH_HOME/garmin.db` (+ InfluxDB if enabled) | file `0600`, directory `0700` |
| InfluxDB / Grafana / notification tokens | `.env` or `config.env` | keep them `0600`; `scripts/init-env.sh` creates `.env` that way |

Logs record exception types and sanitized messages, never payloads or credentials.
`describe_error()` removes the email, password and code from any error text before logging it.

## Threat model

**In scope (what the defaults defend against)**

- *Other people on your network.* The login page binds to `127.0.0.1` by default. Docker publishes
  every port on the host's loopback only. Binding elsewhere needs an explicit choice and logs a warning.
- *Cross-site requests and DNS rebinding while the login page is open.* A per-process CSRF token on
  every form (including "start over"), an Origin/Referer check on every POST, a Host-header allowlist
  (loopback names, the bound address, `GARMIN_LOGIN_ALLOWED_HOSTS`), strict Content-Length
  handling, no cookies, `X-Frame-Options: DENY` and a strict Content-Security-Policy.
- *Locking your Garmin account.* Backoff after failed sign-ins (1, 2, 4, 8, 15 min; at most 8 per 24 h,
  persisted across restarts) and at most 3 MFA codes per sign-in.
- *An assistant changing things.* The MCP server opens SQLite read-only (`mode=ro`), has no
  write tools and never contacts Garmin. That only holds if the assistant can't run *other*
  commands. When Claude reaches a home server over SSH, use a dedicated key with
  `command="…/garmin-health mcp",restrict` in `authorized_keys` (see the README). Otherwise the
  same key gives a shell.
- *Prompt injection via your own data.* Activity names are free text. The MCP instructions tell
  the model to treat them as data, but don't give an assistant that reads them dangerous tools
  in the same session.

**Out of scope (you have to handle these)**

- *Anyone with a shell as your user, or root, on the machine.* They can read the tokens and the
  database. Use full-disk encryption and keep the machine patched.
- *Plain HTTP on a non-loopback address.* If you bind the login page to a LAN IP, your password
  crosses that network unencrypted. Use loopback (with an SSH tunnel: `ssh -L 8795:127.0.0.1:8795 server`)
  or a VPN that encrypts end to end.
- *What you send to an AI provider.* When Claude calls a tool, the result becomes part of the
  conversation and is processed by Anthropic under your account's terms.
- *Garmin's reaction.* Garmin's terms prohibit automated access. Your account could be
  rate-limited or suspended. The defaults keep traffic low, but the risk is yours.
- *Garmin's own security, and the `garminconnect` library.* Pin and review dependency updates
  (`uv.lock`) if this matters to you.
- *Backups.* `garmin.db` holds sensitive health data. Encrypt any backup of it.

## Hardening checklist

- [ ] Leave `GARMIN_LOGIN_HOST` at `127.0.0.1` (use an SSH tunnel to reach it remotely).
- [ ] Notifications: ntfy.sh is a third party and topics are readable by anyone who knows the name.
      Use a long random topic or your own ntfy server with a token. Messages only say "login
      succeeded/failed" or "tokens expired", never health data, and emails and tokens are redacted.
- [ ] In Docker, the sync container receives only its own settings (not the Grafana or InfluxDB
      admin passwords), but its `INFLUX_TOKEN` is the InfluxDB admin token, for simplicity. For more
      isolation, create a token scoped to the `garmin` bucket and give the `garmin` service that one.
- [ ] Remote MCP over SSH: dedicated key, `command=`/`restrict` in `authorized_keys`, `IdentitiesOnly=yes`.
- [ ] To log out everywhere, delete `tokens/` and change your Garmin password. That revokes the tokens.
