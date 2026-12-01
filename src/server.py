"""MCP server: registers the calendar functions as tools and runs over stdio.

The actual Google Calendar logic lives in google_calendar_tools.py.
"""

import asyncio
import json
from collections.abc import Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import google_calendar_tools as gcal

# create the MCP server
server = MCPServer(name="Calendar", version="1.0.0")


async def _call(func: Callable[..., dict], *args) -> str:
    """Run a calendar function and return its result as JSON."""
    try:
        # googleapiclient is blocking, so run it off the event loop
        result = await asyncio.to_thread(func, *args)
    except ValueError as err:  # bad input from the caller
        raise ToolError(str(err)) from None
    except gcal.CalendarError as err:  # Google problem: report it as data
        result = {"error": str(err)}
    return json.dumps(result)


# register the tools to MCP
@server.tool()
async def getMyCalendarDataByDate(date: str) -> str:
    """Get the calendar events (up to 10) for one day.

    `date` is an ISO date or datetime, e.g. 2026-12-01. Dates without a timezone
    use the calendar's timezone.
    """
    return await _call(gcal.get_events_by_date, date)


@server.tool()
async def getEventsInRange(start: str, end: str) -> str:
    """Get calendar events between two dates (inclusive), up to 50, max 31 days.

    Use for questions like "what's on my calendar this week?".
    `start` and `end` are ISO dates or datetimes, e.g. 2026-11-30 and 2026-12-06.
    """
    return await _call(gcal.get_events_in_range, start, end)


@server.tool()
async def searchEvents(query: str) -> str:
    """Search upcoming calendar events (up to 10) by text, e.g. "dentist".

    Matches the event title, description, location and attendees.
    """
    return await _call(gcal.search_events, query)


@server.tool()
async def getNextEvent() -> str:
    """Get the next calendar event that hasn't started yet."""
    return await _call(gcal.get_next_event)


@server.tool()
async def findFreeSlots(
    date: str, duration_minutes: int, day_start: str = "09:00", day_end: str = "18:00"
) -> str:
    """Find free time slots of at least `duration_minutes` on a given day.

    Only looks between `day_start` and `day_end` (HH:MM, calendar timezone).
    For today, times that have already passed are skipped. All-day events and
    events marked "Free" don't count as busy.
    """
    return await _call(gcal.find_free_slots, date, duration_minutes, day_start, day_end)


def main() -> None:
    # stdio transport
    server.run("stdio")
