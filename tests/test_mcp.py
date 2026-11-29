import asyncio

from garmin_health import mcp_server, sync


def test_tools_listed_and_callable(home, fake_garmin):
    sync.sync(days=5, p=home, pause=0, garmin=fake_garmin())

    async def run():
        tools = await mcp_server.mcp.list_tools()
        names = {t.name for t in tools}
        assert {
            "get_daily_summary",
            "get_sleep",
            "get_hrv",
            "get_body_battery",
            "get_activities",
            "compare_to_baseline",
            "get_training_readiness",
            "get_sync_status",
        } <= names
        assert all(t.annotations.read_only_hint for t in tools)
        return await mcp_server.mcp.call_tool("get_daily_summary", {})

    res = asyncio.run(run())
    assert res is not None


def test_no_db_yet(home):
    out = mcp_server.get_daily_summary()
    assert out["error"] == "no data yet"
    assert mcp_server.get_sync_status()["logged_in"] is False
