"""Google Calendar logic: talks to the Google Calendar API and shapes the results.

Everything here is plain (blocking) Python that returns dicts. server.py wraps these
functions as MCP tools. Errors:
  - ValueError     -> the caller passed bad input (e.g. an invalid date)
  - CalendarError  -> Google couldn't be reached or refused the request
"""

import os
from datetime import date as Date, datetime, time, timedelta, timezone
from functools import cache
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

load_dotenv()

API_KEY = os.environ.get("GOOGLE_PUBLIC_API_KEY")
CALENDAR_ID = os.environ.get("CALENDAR_ID")

MAX_RESULTS = 10  # events returned by "list" style tools
MAX_RANGE_DAYS = 31  # longest range getEventsInRange accepts


class CalendarError(Exception):
    """Google Calendar returned an error. The message is safe to show (no API key)."""


# --------------------------------------------------------------------------- #
# Talking to Google
# --------------------------------------------------------------------------- #


@cache
def _service():
    """Build the Calendar API client once and reuse it."""
    if not API_KEY or not CALENDAR_ID:
        raise CalendarError("GOOGLE_PUBLIC_API_KEY and CALENDAR_ID must be set (see .env.example).")
    return build("calendar", "v3", developerKey=API_KEY, cache_discovery=False)


def _execute(request) -> dict:
    try:
        return request.execute()
    except HttpError as err:
        # use only the reason: str(err) includes the request URL, which contains the API key
        raise CalendarError(f"Google API error {err.status_code}: {err.reason}") from None
    except Exception as err:  # network problems etc.
        raise CalendarError(f"Could not reach Google Calendar: {type(err).__name__}") from None


@cache
def _calendar_tz() -> ZoneInfo:
    """The calendar's own timezone (e.g. Asia/Dhaka). Dates without a timezone use it."""
    res = _execute(_service().events().list(calendarId=CALENDAR_ID, maxResults=1, fields="timeZone"))
    return ZoneInfo(res.get("timeZone") or "UTC")


def _to_google_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _fetch_events(
    time_min: datetime,
    time_max: datetime | None = None,
    query: str | None = None,
    max_results: int = MAX_RESULTS,
) -> list[dict]:
    """Return raw Google events overlapping [time_min, time_max), earliest first."""
    params = {
        "calendarId": CALENDAR_ID,
        "timeMin": _to_google_time(time_min),
        "maxResults": max_results,
        "singleEvents": True,  # expand recurring events into individual occurrences
        "orderBy": "startTime",
    }
    if time_max is not None:
        params["timeMax"] = _to_google_time(time_max)
    if query:
        params["q"] = query
    return _execute(_service().events().list(**params)).get("items", [])


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _parse(value: str) -> tuple[datetime, bool]:
    """Parse an ISO date or datetime.

    Returns (timezone-aware datetime, is_date_only). A value without a timezone is
    taken to be in the calendar's timezone.
    """
    value = value.strip()
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(
            f"Invalid date {value!r}. Use ISO format, e.g. 2026-12-01 or 2026-12-01T10:00:00+06:00."
        ) from None

    try:
        Date.fromisoformat(value)
        date_only = True
    except ValueError:
        date_only = False

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_calendar_tz())
    return parsed, date_only


def _day_bounds(value: str) -> tuple[datetime, datetime]:
    """Start and end of the calendar-timezone day containing `value`."""
    tz = _calendar_tz()
    parsed, _ = _parse(value)
    start = datetime.combine(parsed.astimezone(tz).date(), time.min, tz)
    return start, start + timedelta(days=1)


def _event_start(event: dict) -> str:
    # timed events have "dateTime"; all-day events only have "date"
    return event["start"].get("dateTime") or event["start"].get("date")


def _describe(event: dict) -> str:
    return f"{event.get('summary', '(no title)')} at {_event_start(event)}"


def _round_up(dt: datetime, minutes: int) -> datetime:
    dt = dt.replace(second=0, microsecond=0) + (timedelta(minutes=1) if dt.second or dt.microsecond else timedelta())
    extra = -dt.minute % minutes
    return dt + timedelta(minutes=extra)


# --------------------------------------------------------------------------- #
# Public functions (one per MCP tool)
# --------------------------------------------------------------------------- #


def get_events_by_date(date: str) -> dict:
    start, end = _day_bounds(date)
    return {"meetings": [_describe(e) for e in _fetch_events(start, end)]}


def get_events_in_range(start: str, end: str) -> dict:
    range_start, _ = _parse(start)
    range_end, end_is_date_only = _parse(end)
    if end_is_date_only:
        range_end += timedelta(days=1)  # "until 2026-12-06" includes all of the 6th

    if range_end <= range_start:
        raise ValueError("end must be after start.")
    if range_end - range_start > timedelta(days=MAX_RANGE_DAYS):
        raise ValueError(f"Range is too long; use at most {MAX_RANGE_DAYS} days.")

    events = _fetch_events(range_start, range_end, max_results=50)
    return {"meetings": [_describe(e) for e in events]}


def search_events(query: str) -> dict:
    query = query.strip()
    if not query:
        raise ValueError("query must not be empty.")
    events = _fetch_events(datetime.now(timezone.utc), query=query)
    return {"meetings": [_describe(e) for e in events]}


def get_next_event() -> dict:
    now = datetime.now(timezone.utc)
    tz = _calendar_tz()
    # Google returns events that haven't *ended* yet, which includes one already in
    # progress; skip those so we report the next one to *start*.
    for event in _fetch_events(now):
        start, _ = _parse(_event_start(event))
        start = start if "dateTime" in event["start"] else start.replace(tzinfo=tz)
        if start > now:
            return {"next": _describe(event)}
    return {"next": None}


def find_free_slots(
    date: str,
    duration_minutes: int,
    day_start: str = "09:00",
    day_end: str = "18:00",
) -> dict:
    if duration_minutes <= 0:
        raise ValueError("duration_minutes must be greater than 0.")
    try:
        open_at, close_at = time.fromisoformat(day_start), time.fromisoformat(day_end)
    except ValueError:
        raise ValueError("day_start and day_end must be times like 09:00.") from None

    tz = _calendar_tz()
    day = _day_bounds(date)[0].date()
    window_start = datetime.combine(day, open_at, tz)
    window_end = datetime.combine(day, close_at, tz)
    if window_end <= window_start:
        raise ValueError("day_end must be later than day_start.")

    # for today, don't suggest times that have already passed
    window_start = max(window_start, _round_up(datetime.now(tz), 15))

    busy: list[tuple[datetime, datetime]] = []
    if window_start < window_end:
        for event in _fetch_events(window_start, window_end, max_results=250):
            # all-day events and events marked "Free" don't block time
            if "dateTime" not in event["start"] or event.get("transparency") == "transparent":
                continue
            busy.append(
                (
                    datetime.fromisoformat(event["start"]["dateTime"]),
                    datetime.fromisoformat(event["end"]["dateTime"]),
                )
            )

    # walk through busy blocks in order; any gap long enough is a free slot
    duration = timedelta(minutes=duration_minutes)
    slots: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for busy_start, busy_end in sorted(busy):
        if busy_start - cursor >= duration:
            slots.append((cursor, busy_start))
        cursor = max(cursor, busy_end)
    if window_end - cursor >= duration:
        slots.append((cursor, window_end))

    return {
        "date": day.isoformat(),
        "timezone": str(tz),
        "free_slots": [f"{s.astimezone(tz):%H:%M}-{e.astimezone(tz):%H:%M}" for s, e in slots],
    }
