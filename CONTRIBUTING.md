# Contributing

Thanks for helping. Small, focused pull requests are easiest to review.

## Setup

```sh
uv sync                     # Python 3.12+, installs dev tools (pytest, ruff)
uv run pytest -q            # tests use fixture JSON; they never touch the network
uv run ruff check . && uv run ruff format --check .
```

## Ground rules

- **No real data in the repo.** Fixtures must be synthetic: no names, emails, device IDs,
  locations, or real health numbers. If you capture a new payload from Garmin to build a fixture,
  replace every identifier and value first.
- **No secrets.** `.env`, `config.env`, tokens and `*.db` are git-ignored. Keep it that way.
- **Parsers are pure.** `parse.py` turns raw JSON into rows with no I/O. When Garmin renames
  a field, read both names (`_first(...)`) instead of replacing the old one. Add a fixture
  showing the new shape.
- **Reads go through `api.py`.** The CLI read commands and the MCP tools are thin layers over it;
  add a view there once, then expose it in `read_cli.py` (with a test of its JSON schema) and, if
  useful, as an MCP tool. Schemas are versioned: add fields, never rename or remove them within `/1`.
- **The read side stays read-only.** No writes, no network; MCP tools get `readOnlyHint=True`.
- **Dashboard changes** go in `deploy/grafana/make_dashboard.py`. Regenerate the JSON
  (`uv run python deploy/grafana/make_dashboard.py`) and commit both. CI checks they match.
- Update `CHANGELOG.md` under "Unreleased".

## When Garmin changes something

1. Reproduce with `watch-health -v sync --days 1` and check `logs/sync.log`. Logs show the
   endpoint and exception type, never payloads.
2. Check whether a newer `garminconnect` release fixes it (`uv lock --upgrade-package garminconnect`).
3. If a payload changed shape, fix the parser, add a sanitized fixture, and run `watch-health reparse`
   locally to rebuild your tidy tables from the raw JSON you already have.
