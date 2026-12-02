"""Garmin Connect health data -> local SQLite -> MCP, for one person's watch.

Unofficial; not affiliated with or endorsed by Garmin."""

__version__ = "0.1.1"


def main() -> None:
    from .cli import main as cli_main

    cli_main()
