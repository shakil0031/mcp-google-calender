"""Manual test: start the MCP server over stdio and call every tool like a real client.

Usage:
    uv run test.py              # use today's date
    uv run test.py 2026-12-25   # use a given date
"""

import asyncio
import os
import sys
from datetime import date, timedelta

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def call(session: ClientSession, name: str, args: dict) -> None:
    print(f"\n{name}({', '.join(f'{k}={v!r}' for k, v in args.items())})")
    result = await session.call_tool(name, args)
    text = result.content[0].text if result.content else ""
    print("  ERROR:" if result.is_error else "  ->", text)


async def main(day: str) -> None:
    # run the server the same way Claude would; pass env through so .env / shell vars reach it
    params = StdioServerParameters(
        command="uv",
        args=["run", "mcp-google-calender"],
        env=dict(os.environ),
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            print("Tools:", [t.name for t in tools.tools])

            week_end = (date.fromisoformat(day) + timedelta(days=6)).isoformat()
            await call(session, "getMyCalendarDataByDate", {"date": day})
            await call(session, "getEventsInRange", {"start": day, "end": week_end})
            await call(session, "searchEvents", {"query": "meeting"})
            await call(session, "getNextEvent", {})
            await call(session, "findFreeSlots", {"date": day, "duration_minutes": 60})
            await call(session, "getMyCalendarDataByDate", {"date": "not-a-date"})  # error case


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()))
