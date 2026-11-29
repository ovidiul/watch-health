# garmin-health

Sync your Garmin watch data (sleep, HRV, Body Battery, stress, training readiness, resting
heart rate, VO2 max, activities) from Garmin Connect to a **local SQLite file** on a machine
you own. Optionally mirror it to **InfluxDB + Grafana**. Then let **Claude** read it through a
**read-only MCP server**, so you can ask "how did I sleep this week compared to normal?" and
get an answer built from your own numbers.

It's a **self-hosted, read-only** setup. Your data is stored on your hardware, but it isn't
fully private: Garmin holds it in the first place, and whatever Claude reads goes to Anthropic
as part of the conversation (see [Privacy](#privacy)).

![Diagram: Garmin watch, phone app and Garmin's cloud; a sync job on your machine writes SQLite, optionally InfluxDB and Grafana; a read-only MCP server feeds Claude, which runs in Anthropic's cloud](docs/images/architecture.png)

> **Unofficial, and against Garmin's rules for automated access.** This project is not
> affiliated with, endorsed by or supported by Garmin. It uses the community
> [`garminconnect`](https://github.com/cyberjunky/python-garminconnect) library, which logs in
> and fetches data the way Garmin's own app and website do. Garmin's terms of use prohibit
> automated access to their services, so using it **could get your Garmin account suspended**.
> It can also break whenever Garmin changes something. Official alternatives: the
> [Garmin Connect Developer Program](https://developer.garmin.com/gc-developer-program/)
> (for businesses), and exporting your data from your Garmin account's data management page.
> **Not medical advice:** nothing here or in an assistant's answers replaces a doctor.

## Prerequisites

- **macOS or Linux** (64-bit). Windows isn't supported (WSL2 works). A Raspberry Pi needs a 64-bit OS.
- **Either** Docker with Compose v2 and git, **or** [uv](https://docs.astral.sh/uv/).
- **Claude Desktop or Claude Code** for the assistant part.
- **A Garmin account with a password.** If you sign in to Garmin with Apple or Google, set a
  Garmin password first (Garmin Connect → account settings). If your account uses two-step
  verification, have the code channel ready: email, text message or authenticator app.

## What you get

- **Hourly sync** of the last 3 days into SQLite. Garmin's raw JSON is kept too, so the tidy
  tables can be rebuilt when parsing improves.
- **Login with MFA** at the terminal, or on a small one-time web page bound to `127.0.0.1`.
  **Your password is never stored.** Only Garmin's tokens are saved (`0600`).
- **Read-only MCP server** with 8 tools: `get_daily_summary`, `get_sleep`, `get_hrv`,
  `get_body_battery`, `get_training_readiness`, `get_activities`, `compare_to_baseline`,
  `get_sync_status`. It never calls Garmin and never writes.
- **Grafana dashboard** on InfluxDB, provisioned automatically. It comes with the Docker setup.
  Without Docker you'd have to bring your own InfluxDB and Grafana.
- **Optional push notifications** (ntfy or any webhook) when a login finishes or saved tokens
  stop working. Off by default.
- **Demo data**: `demo-data` fills an *empty* database with synthetic numbers, so you can try
  everything before connecting a real account.

![The provisioned Grafana dashboard, showing synthetic demo data](docs/images/dashboard.png)

---

## Quick start A: Docker (sync + InfluxDB + Grafana + MCP)

```sh
git clone https://github.com/ovidiul/garmin-health.git garmin-health && cd garmin-health
./scripts/init-env.sh                  # .env with random secrets + your time zone
docker compose up -d                   # sync daemon + InfluxDB + Grafana
docker compose run --rm garmin login   # Garmin email, password, then the code if asked
```

Open Grafana at <http://localhost:3000>. The user is `admin`, and the password is
`GRAFANA_ADMIN_PASSWORD` in `.env`. Login syncs the last 3 days. To get more history, go gently:

```sh
docker compose run --rm garmin sync --days 30   # paced at ~1 request/s; wait a day before going further back
```

Prefer a browser for the login? `docker compose --profile login up login`, then open
<http://localhost:8795>. It shows each step (password checked → code sent → code verified →
tokens saved → first sync), survives reloads, and stops after a successful login.

Try it without a Garmin account first:

```sh
docker compose run --rm garmin demo-data           # synthetic data for an empty database
docker compose run --rm garmin demo-data --wipe    # remove it again before your first real login
```

Only want the sync and MCP? In `.env`, set `COMPOSE_PROFILES=` and `INFLUX_URL=` (both empty).
Every port is published on `127.0.0.1` only. Data lives in the `garmin-data` Docker volume.

## Quick start B: no Docker (uv)

```sh
uv tool install git+https://github.com/ovidiul/garmin-health      # puts garmin-health in ~/.local/bin
# (or just try it: uvx --from git+https://github.com/ovidiul/garmin-health garmin-health --help)

garmin-health login            # email, password and the MFA code; then syncs 3 days
garmin-health sync --days 30   # more history, paced gently
garmin-health status           # logged in? last sync? time zone? row counts
```

Then run `garmin-health sync` every hour:

| Scheduler | How |
|---|---|
| systemd (Linux, user units) | [`deploy/systemd/`](deploy/systemd/). Install steps are at the top of the `.timer` file |
| launchd (macOS) | [`deploy/launchd/com.example.garmin-health.sync.plist`](deploy/launchd/com.example.garmin-health.sync.plist) |
| cron | [`deploy/cron/crontab.example`](deploy/cron/crontab.example) |
| none | `garmin-health daemon --every 60` in tmux or screen |

Settings (time zone, InfluxDB, login page, notifications) go in
`~/garmin-health-data/config.env`. Copy [`.env.example`](.env.example) there and keep only what you need.
**Set `GARMIN_TZ`** if the machine's clock isn't in your time zone.

## Connect Claude (MCP)

The server speaks MCP over stdio: `garmin-health mcp`. It needs no network access to Garmin.

**Same machine**

```sh
claude mcp add garmin-health -- ~/.local/bin/garmin-health mcp          # Claude Code
claude mcp add garmin-health -- docker exec -i garmin-health garmin-health mcp   # Docker install
```

**Data on a home server, Claude on your laptop: use a dedicated, locked-down SSH key**

A normal SSH key would let anything that can start the MCP command (including an AI agent)
run any command on the server. A forced command limits this key to the MCP server:

```sh
# on the laptop
ssh-keygen -t ed25519 -N "" -C garmin-mcp -f ~/.ssh/garmin_mcp
cat ~/.ssh/garmin_mcp.pub
# on the server: add ONE line to ~/.ssh/authorized_keys (full path: no login shell PATH here)
command="/home/YOU/.local/bin/garmin-health mcp",restrict ssh-ed25519 AAAA...your-key... garmin-mcp
# on the laptop
claude mcp add garmin-health -- ssh -T -i ~/.ssh/garmin_mcp -o IdentitiesOnly=yes -o BatchMode=yes my-server
```

**Claude Desktop**: Settings → Developer → Edit Config (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "garmin-health": {
      "command": "/Users/YOU/.local/bin/garmin-health",
      "args": ["mcp"]
    }
  }
}
```

Use full paths: Claude Desktop doesn't read your shell's `PATH`. For the server setup above, use
`"command": "/usr/bin/ssh"` and
`"args": ["-T", "-i", "/Users/YOU/.ssh/garmin_mcp", "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "my-server"]`.
For Docker, use `"command": "/usr/local/bin/docker"` and
`"args": ["exec", "-i", "garmin-health", "garmin-health", "mcp"]`.

Then ask things like:

- "How does my last week compare to my normal? Use compare_to_baseline."
- "Show my HRV against Garmin's baseline band for the last 30 days."
- "I'm flying nine time zones west on Friday. Given my sleep and training load, plan my next 7 days."

## Reaching Grafana or the login page from another device

Everything listens on `127.0.0.1`. From your laptop or phone, use an SSH tunnel:

```sh
ssh -N -L 3000:localhost:3000 -L 8795:localhost:8795 my-server   # then open http://localhost:3000
```

Or use a VPN such as Tailscale. With the no-Docker login page, bind it to the VPN address
(`GARMIN_LOGIN_HOST=100.x.y.z`, plus that machine's VPN name in `GARMIN_LOGIN_ALLOWED_HOSTS`).
Don't publish either one on the internet. The login page is plain HTTP.

## Commands

```text
garmin-health login [--email E] [--days N]  terminal login (MFA supported), then sync N days
garmin-health login-web [--host H --port P] one-time login page (127.0.0.1:8795 by default)
garmin-health sync [--days N] [--force]     pull the last N days (default 3; --force ignores rate-limit back-off)
garmin-health daemon [--every MIN]          sync now and every MIN minutes (the Docker default)
garmin-health status                        login state, last sync, time zone, row counts
garmin-health mcp                           read-only MCP server on stdio
garmin-health influx-backfill               re-write every stored day to InfluxDB
garmin-health reparse                       rebuild tidy tables from the stored raw JSON
garmin-health demo-data [--days N | --wipe] synthetic data for an empty DB / remove it
```

Being gentle with Garmin is built in. API calls are spaced out, and more so for backfills.
After Garmin answers "too many requests", scheduled runs pause for 1 h, then 2, 4 and 8, up to
12 h. `sync` exits quietly before the first login, so a scheduled job is harmless until then.

## Where things live

`GARMIN_HEALTH_HOME` (default `~/garmin-health-data`, `/data` in Docker), mode `0700`, files `0600`:

| Path | What |
|---|---|
| `garmin.db` | SQLite: `raw` (JSON per endpoint/day) plus `daily`, `sleep`, `hrv`, `readiness`, `activities`, `sync_runs`, `meta`. Schema-versioned and migrated automatically |
| `tokens/garmin_tokens.json` | Garmin tokens. Delete the folder to log out |
| `config.env` | optional settings (see `.env.example`) |
| `sync_state.json`, `login_failures.json` | last sync result, rate-limit back-off, login back-off |
| `logs/` | one rotating log per command (`sync.log`, `login.log`, `login-web.log`, `mcp.log`, `status.log`). No payloads, no credentials |

Logs also go to stderr, so `docker logs garmin-health` and `journalctl` show them.
Set `GARMIN_LOG_STDERR=0` to silence stderr (e.g. under cron).

## Privacy

- Your data is stored **on your machine**: SQLite, plus InfluxDB if you use it. It's readable only by your user.
- **Garmin** already has all of it. This tool doesn't change that.
- **Anthropic** receives whatever Claude reads through the MCP tools, as part of your conversation.
- **Activity names** often contain a city, and the raw data includes activity start
  coordinates. The MCP tools return activity names but not coordinates.
- **ntfy.sh** (if you use it for notifications) is a third-party service. Messages only say
  "login succeeded/failed" or "tokens expired", never health data. Self-host ntfy if you prefer.

See [SECURITY.md](SECURITY.md) for the threat model.

## When Garmin breaks it

This project is new, and the library it depends on is reverse-engineered, so expect occasional
breakage. Typical symptoms: `auth_failed` or `error` in `garmin-health status`, or a run of
endpoint errors in `logs/sync.log`.

1. Update: `uv tool upgrade garmin-health`, or `git pull && docker compose build`. A newer
   `garminconnect` release may already fix it.
2. Log in again: `garmin-health login`.
3. Your data is safe either way. SQLite keeps everything already synced, and the raw JSON can be re-parsed later.

## Troubleshooting

- **Grafana shows no "Garmin health" dashboard / datasource.** Docker couldn't mount
  `deploy/grafana/`. Keep the repo under your home directory: Docker Desktop and Colima only
  share certain folders by default, and `/tmp` usually isn't one of them.
- **Dates look a day off.** Set `GARMIN_TZ` (see `garmin-health status` → `timezone`).
- **"this database holds demo data".** Run `garmin-health demo-data --wipe`.
- **Login page says "Unexpected Host header".** Open it by the address it printed, or add your
  host name to `GARMIN_LOGIN_ALLOWED_HOSTS`.

## Development

```sh
uv sync
uv run pytest           # fixtures only, never touches the network
uv run ruff check . && uv run ruff format --check .
uv run python deploy/grafana/make_dashboard.py   # regenerate the dashboard JSON
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE). Garmin, Garmin Connect, Forerunner and Body Battery are trademarks of Garmin Ltd.
or its subsidiaries. They're used here only to say what the tool works with.
