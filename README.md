# watch-health

**Your Garmin Connect watch data, on your machine, ready for any AI agent.**

watch-health syncs sleep, HRV, Body Battery, stress, resting heart rate, training load, VO2 max and
activities from Garmin Connect into a **local SQLite file**. Then you, a script or an AI agent
(Claude Code, Codex, Gemini CLI, …) can ask it things with one command:

```console
$ watch-health context            # compact JSON snapshot: today, last 7 days, what's unusual
$ watch-health compare --format table
$ watch-health sleep --days 14
```

Every read command prints **JSON by default** (`--format table` for people), never touches the
network and never writes. For Claude Desktop and the Claude mobile apps there's also a
**read-only MCP server** over the same functions. An optional **InfluxDB + Grafana** dashboard
comes with the Docker setup.

Read the full write-up: [How I turned my Garmin watch into a self-hosted AI health assistant](https://thinkovi.com/garmin-watch-self-hosted-ai-health-assistant/).

![Diagram: Garmin watch, phone app and Garmin's cloud; a sync job on your machine writes SQLite, optionally InfluxDB and Grafana; read-only CLI and MCP server feed your AI agent, whose model runs in the provider's cloud](https://raw.githubusercontent.com/ovidiul/watch-health/main/docs/images/architecture.png)

It's **self-hosted and read-only, not fully private.** Garmin holds the data in the first place,
and whatever your agent reads goes to its AI provider as part of the conversation (see [Privacy](#privacy)).

> **Unofficial, and against Garmin's rules for automated access.** watch-health is not affiliated
> with, endorsed by or supported by Garmin. It uses the community
> [`garminconnect`](https://github.com/cyberjunky/python-garminconnect) library, which logs in and
> fetches data the way Garmin's own app and website do. Garmin's terms of use prohibit automated
> access, so using it **could get your Garmin account suspended**, and it can break whenever Garmin
> changes something. Official alternatives: the
> [Garmin Connect Developer Program](https://developer.garmin.com/gc-developer-program/) (for
> businesses), and the data export in your Garmin account settings.
> **Not medical advice:** nothing here or in an assistant's answers replaces a doctor.

## Prerequisites

- **macOS or 64-bit Linux** (Windows: use WSL2; Raspberry Pi: 64-bit OS).
- **Either** Docker with Compose v2 and git, **or** git and [uv](https://docs.astral.sh/uv/).
- **A Garmin account password.** If you sign in with Apple or Google, set a Garmin password first.
  If you use two-step verification, have the code channel ready (email, text or authenticator app).
- An AI agent if you want one: anything that can run a command (Claude Code, Codex, Gemini CLI…),
  or Claude Desktop/mobile via MCP.

## Install

### A. Docker (sync + read commands + MCP + InfluxDB/Grafana)

```sh
git clone --branch v0.1.0 https://github.com/ovidiul/watch-health.git && cd watch-health
./scripts/init-env.sh                   # .env (your time zone) + .secrets/ (random passwords)
docker compose up -d                    # hourly sync + InfluxDB + Grafana
docker compose run --rm sync login      # Garmin email, password, then the code if asked
docker compose run --rm -T mcp today    # ask your data (offline, read-only container)
```

Grafana is at <http://localhost:3000> (user `admin`, password in `.secrets/grafana-admin-password`).
Prefer a browser for the login? `docker compose --profile login up login` prints a one-time
`http://localhost:8795/?k=…` link. Try everything first with synthetic data:
`docker compose run --rm sync demo-data` (remove it with `demo-data --wipe` before logging in).

![The provisioned Grafana dashboard, showing synthetic demo data](https://raw.githubusercontent.com/ovidiul/watch-health/main/docs/images/dashboard.png)

### B. No Docker (uv)

The lockfile-respecting way (exact, tested dependency versions):

```sh
git clone --branch v0.1.0 https://github.com/ovidiul/watch-health.git ~/watch-health
cd ~/watch-health && uv sync --frozen --no-dev
ln -s ~/watch-health/.venv/bin/watch-health ~/.local/bin/watch-health
watch-health login                      # then it syncs the last 3 days
watch-health sync --days 30             # more history, paced ~1 request/s; go further back another day
```

From PyPI (once published there; dependencies resolved within the declared bounds):

```sh
uv tool install watch-health        # or: pipx install watch-health
```

Or straight from the tag, without PyPI: `uv tool install git+https://github.com/ovidiul/watch-health@v0.1.0`.

Then run `watch-health sync` hourly: [systemd user units](https://github.com/ovidiul/watch-health/tree/main/deploy/systemd) (install steps in the
`.timer`), [launchd](https://github.com/ovidiul/watch-health/blob/main/deploy/launchd/com.example.watch-health.sync.plist), [cron](https://github.com/ovidiul/watch-health/blob/main/deploy/cron/crontab.example),
or `watch-health daemon`. Settings go in `~/watch-health-data/config.env` (see [`.env.example`](https://github.com/ovidiul/watch-health/blob/main/.env.example));
set **`WATCH_HEALTH_TZ`** if the machine's clock isn't in your time zone. Without Docker there's no
dashboard unless you bring your own InfluxDB and Grafana.

## Ask your data (CLI)

| Command | What |
|---|---|
| `today` | last night's sleep and HRV, today's numbers so far, latest workout |
| `context [--days N]` | compact snapshot for an agent: today + N days + what's unusual + workouts |
| `summary --days N` | one merged record per day |
| `sleep`, `hrv`, `body-battery`, `readiness` `--days N` | per-day detail |
| `activities --days N [--type running]` | workouts, newest first |
| `compare [--recent 7 --baseline 28 --metrics hrv,sleep_hours]` | recent vs your own baseline |
| `status` | logged in? last sync? time zone? |

All take `--format json|table`; ranges take `--days N` or `--start/--end YYYY-MM-DD`. Exit codes:
0 ok, 2 bad input, 3 no data yet, 1 other; errors are JSON too. Schemas, examples and agent
recipes: **[AGENTS.md](https://github.com/ovidiul/watch-health/blob/main/AGENTS.md)**.

## Use with AI agents

Any agent that can run a shell command can use it: tell it "run `watch-health context` and
`watch-health --help` to answer questions about my sleep and training". Details for Claude Code,
Codex, Gemini CLI, cron/scripts and remote use are in [AGENTS.md](https://github.com/ovidiul/watch-health/blob/main/AGENTS.md).

**Data on a home server, agent on your laptop:** give the agent a dedicated SSH key that can only
run the read commands (and the MCP server) via `watch-health agent`:

```sh
# laptop: a key just for this (no passphrase so tools can use it unattended; or use ssh-agent)
ssh-keygen -t ed25519 -N "" -C watch-health-agent -f ~/.ssh/watch_health_agent
# server: ONE line in ~/.ssh/authorized_keys (full path; from= limits where the key works)
from="192.0.2.10",command="/home/YOU/.local/bin/watch-health agent",restrict ssh-ed25519 AAAA… watch-health-agent
# laptop
ssh -i ~/.ssh/watch_health_agent -o IdentitiesOnly=yes my-server context      # any read command
ssh -i ~/.ssh/watch_health_agent -o IdentitiesOnly=yes my-server sync         # refused: not_allowed
```

The forced command ignores whatever else the client asks for, and `restrict` disables port
forwarding, agent forwarding and PTYs. Keep shell start-up files quiet for non-interactive
shells: anything your `.bashrc`/`.zshrc` prints breaks the JSON and the MCP protocol.

## Claude Desktop / Claude mobile (MCP)

The MCP server (`watch-health mcp`, stdio) exposes the same views as tools (`get_context`,
`get_today`, `get_daily_summary`, `get_sleep`, `get_hrv`, `get_body_battery`,
`get_training_readiness`, `get_activities`, `compare_to_baseline`, `get_sync_status`).

```sh
claude mcp add watch-health -- ~/.local/bin/watch-health mcp                                   # same machine
claude mcp add watch-health -- docker compose -f ~/watch-health/docker-compose.yml run --rm -T mcp   # Docker
claude mcp add watch-health -- ssh -T -i ~/.ssh/watch_health_agent -o IdentitiesOnly=yes -o BatchMode=yes my-server mcp
```

Claude Desktop (`claude_desktop_config.json`, Settings → Developer → Edit Config) needs full paths:

```json
{"mcpServers": {"watch-health": {"command": "/Users/YOU/.local/bin/watch-health", "args": ["mcp"]}}}
```

The Docker `mcp` service runs with no network, the data volume mounted read-only, a read-only
root filesystem and no capabilities; it reads a consistent snapshot the sync writes after every run.

## Reaching Grafana or the login page remotely

Everything listens on `127.0.0.1`. Use an SSH tunnel
(`ssh -N -L 3000:localhost:3000 -L 8795:localhost:8795 my-server`) or a VPN such as Tailscale. The
no-Docker login page can bind to a VPN address (`WATCH_HEALTH_LOGIN_HOST`, plus the machine's VPN
name in `WATCH_HEALTH_LOGIN_ALLOWED_HOSTS`); it also needs the one-time `?k=` link it prints. Never
publish either on the internet: the login page is plain HTTP.

## All commands

```text
read:   today | context | summary | sleep | hrv | body-battery | readiness | activities | compare | status
setup:  login | login-web | sync [--days N] [--force] | daemon [--every MIN] | demo-data [--wipe]
other:  mcp | agent | influx-backfill | reparse
```

`watch-health <command> --help` documents each one (agents read it as the manual). Sync is gentle
by design: spaced-out requests, slower for backfills, and after a "too many requests" answer it
pauses scheduled runs for 1 h, then 2, 4, 8, up to 12 h.

## Where things live

`WATCH_HEALTH_HOME` (default `~/watch-health-data`, `/data` in Docker), mode `0700`, files `0600`:
`garmin.db` (SQLite, schema-versioned), `garmin.snapshot.db` (read-only copy for readers on a
read-only mount), `tokens/` (Garmin tokens; delete to log out), `config.env`, `sync_state.json`,
`login_failures.json`, `logs/` (one rotating log per command, no payloads or credentials). Logs
also go to stderr (`docker logs`, journald); `WATCH_HEALTH_LOG_STDERR=0` silences that.

## Privacy

- Your copy lives **on your machine**. **Garmin** already has all of it.
- Whatever your agent reads goes to **its AI provider** (Anthropic, OpenAI, Google…) as part of the conversation.
- **Activity names** often contain a city, and the raw data has activity start coordinates. Read
  commands return names (sanitised, capped at 100 characters) but never coordinates.
- **ntfy.sh**, if you use it for notifications, is a third party. Messages never contain health data.

See [SECURITY.md](https://github.com/ovidiul/watch-health/blob/main/SECURITY.md) for the threat model and hardening.

## When Garmin breaks it

This project is new and the library it relies on is reverse-engineered, so expect breakage.
Symptoms: `auth_failed` or `error` in `watch-health status`, or endpoint errors in `logs/sync.log`.
Update (`git pull --tags && git checkout <newest tag> && uv sync --frozen`, or rebuild the image),
then `watch-health login` again. Already-synced data stays safe in SQLite.

## Troubleshooting

- **Grafana has no dashboard/datasource:** Docker couldn't mount `deploy/`. Keep the repo under your
  home directory (Docker Desktop and Colima share only some folders; `/tmp` usually isn't one).
- **Dates a day off:** set `WATCH_HEALTH_TZ`.
- **"this database holds demo data":** `watch-health demo-data --wipe`.
- **Login page says 403:** open the exact `/?k=…` link it printed when it started.

## Development

```sh
uv sync && uv run pytest && uv run ruff check . && uv run ruff format --check .
uv run python deploy/grafana/make_dashboard.py   # regenerate the dashboard JSON
```

See [CONTRIBUTING.md](https://github.com/ovidiul/watch-health/blob/main/CONTRIBUTING.md).

## License

[MIT](https://github.com/ovidiul/watch-health/blob/main/LICENSE). Garmin, Garmin Connect, Forerunner and Body Battery are trademarks of Garmin Ltd. or
its subsidiaries, used here only to say what this tool works with.
