# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-11-29

### Added
- Agent-friendly read commands (`today`, `context`, `summary`, `sleep`, `hrv`, `body-battery`,
  `readiness`, `activities`, `compare`): JSON by default with versioned schemas, `--format table`,
  documented exit codes, sanitised text. One implementation (`api.py`) shared with the MCP server,
  which gains `get_today` and `get_context`. `agent` entrypoint for SSH forced commands. AGENTS.md.
- Security hardening: login page one-time access key + cookie, connection cap and timeouts,
  extra response headers; read-only, offline `mcp` Docker service reading a snapshot; bucket-scoped
  InfluxDB tokens minted by `influx-init`; secrets as files; read-only containers with all
  capabilities dropped; images and actions pinned by digest/SHA; systemd sandboxing.
- Sync from Garmin Connect (`garminconnect` 0.3) into SQLite: sleep, HRV, Body Battery,
  stress, training readiness (Morning Report), training status / load, VO2 max, SpO2,
  respiration, daily summary and activities. Raw JSON is kept per endpoint and day; `reparse`
  rebuilds tidy tables.
- Terminal login with MFA, and a one-time local web login page with a step-by-step status
  panel, persisted pending-MFA state, CSRF protection, retry limits and backoff.
- Read-only MCP server with 8 tools, including `compare_to_baseline`.
- Optional InfluxDB mirror and a generated Grafana dashboard.
- Docker image and `docker compose` setup (sync daemon, optional InfluxDB + provisioned Grafana,
  login page profile). Examples for systemd, launchd and cron.
- Optional notifications to ntfy or a JSON webhook (login outcome, expired tokens).
- `demo-data` command with synthetic data, marked so real syncs refuse to mix with it; `--wipe`.
- Time-zone-aware "today" (`WATCH_HEALTH_TZ`) for sync windows and MCP date ranges.
- Schema migrations (`PRAGMA user_version`).
- Rate-limit back-off (1 h doubling to 12 h) and gentler pacing for backfills.
- Login page hardening: Host allowlist, Origin check, POST-only "start over", strict Content-Length.
