# mcp-google-calender

An **MCP (Model Context Protocol) server** that gives AI assistants like Claude access to a Google Calendar.
Ask questions in plain language, such as *"What's on my calendar this week?"* or *"When am I free for an hour tomorrow?"*,
and Claude calls this server's tools to get the answer from your real calendar.

Written in Python, it runs over **stdio** and reads from a **public** Google Calendar using an API key.

```
You:     When am I free for an hour tomorrow?
Claude:  → calls findFreeSlots(date="2026-12-02", duration_minutes=60)
         ← {"free_slots": ["09:00-11:00", "14:30-18:00"]}
Claude:  You're free from 9–11 am and from 2:30–6 pm tomorrow.
```

---

## Features

- **5 calendar tools**: daily events, date ranges, text search, next event, and free-slot finding
- **Free-slot finder**: merges overlapping meetings, ignores all-day and "Free" events, and skips times that have already passed
- **Timezone-aware**: uses the calendar's own timezone (for example `Asia/Dhaka`), so "today" means *your* today, not UTC
- **Safe error handling**: Google errors are returned as data, and the API key never appears in error messages
- **Non-blocking**: the blocking Google client runs on a worker thread, so the server stays responsive
- **Clean separation**: the MCP layer (`server.py`) is separate from the calendar logic (`google_calendar_tools.py`)

---

## Tools

| Tool | Example question | Returns |
|---|---|---|
| `getMyCalendarDataByDate(date)` | "What's on today?" | `{"meetings": ["<title> at <start>", ...]}` (up to 10) |
| `getEventsInRange(start, end)` | "What's on this week?" | `{"meetings": [...]}` (up to 50; max 31 days; `end` inclusive) |
| `searchEvents(query)` | "When is my dentist appointment?" | `{"meetings": [...]}` (upcoming events, up to 10) |
| `getNextEvent()` | "What's my next meeting?" | `{"next": "<title> at <start>"}` or `{"next": null}` |
| `findFreeSlots(date, duration_minutes, day_start="09:00", day_end="18:00")` | "When am I free for an hour tomorrow?" | `{"date", "timezone", "free_slots": ["09:00-10:00", ...]}` |

**Input format:** dates are ISO 8601, either `2026-12-01` or `2026-12-01T10:00:00+06:00`. A date without a timezone uses the calendar's timezone.

**Errors:**
- An invalid input, such as `"not-a-date"`, returns an MCP tool error with a clear message.
- A Google problem, such as a bad key or a network failure, returns `{"error": "..."}`.

---

## Architecture

### High-level overview

```mermaid
flowchart LR
    U[👤 User] -->|"When am I free tomorrow?"| C[Claude<br/>Desktop / Code]
    C <-->|"MCP over stdio<br/>(JSON-RPC)"| S["server.py<br/>MCP server"]
    S -->|calls| T["google_calendar_tools.py<br/>calendar logic"]
    T -->|"HTTPS + API key"| G[(Google Calendar API v3)]
    E[".env<br/>API key + Calendar ID"] -.->|loaded at startup| T
```

**How the pieces fit together:**

1. **Claude** starts the server as a child process (`uv run mcp-google-calender`) and sends it JSON messages over stdin/stdout.
2. **`server.py`** is the MCP layer. It registers the five tools, receives tool calls, runs the matching function off the event loop, and returns JSON.
3. **`google_calendar_tools.py`** is the business logic. It parses dates, works out time ranges in the calendar's timezone, calls Google, and turns the raw events into simple results.
4. **Google Calendar API** returns the events of the public calendar.

### Request flow (one tool call)

```mermaid
sequenceDiagram
    participant C as Claude
    participant S as server.py
    participant T as google_calendar_tools.py
    participant G as Google Calendar API

    C->>S: call findFreeSlots(date="2026-12-02", duration_minutes=60)
    S->>S: asyncio.to_thread(...) → run on a worker thread
    S->>T: find_free_slots("2026-12-02", 60, "09:00", "18:00")
    T->>G: events.list(fields=timeZone)  (first call only, cached)
    G-->>T: {"timeZone": "Asia/Dhaka"}
    T->>T: window = 09:00–18:00 Asia/Dhaka
    T->>G: events.list(timeMin, timeMax, singleEvents, orderBy=startTime)
    G-->>T: events
    T->>T: drop all-day / "Free" events → sort → find gaps ≥ 60 min
    T-->>S: {"free_slots": ["09:00-11:00", "14:30-18:00"], ...}
    S-->>C: JSON string
```

### Layers inside `google_calendar_tools.py`

```mermaid
flowchart TB
    subgraph Public["Public functions (one per tool)"]
        A1[get_events_by_date]
        A2[get_events_in_range]
        A3[search_events]
        A4[get_next_event]
        A5[find_free_slots]
    end
    subgraph Helpers["Helpers"]
        H1["_parse<br/>ISO string → datetime"]
        H2["_day_bounds<br/>midnight → midnight"]
        H3["_describe<br/>event → 'title at start'"]
        H4["_round_up<br/>next 15-min mark"]
    end
    subgraph Google["Google access"]
        G1["_fetch_events<br/>events.list wrapper"]
        G2["_calendar_tz<br/>calendar timezone (cached)"]
        G3["_execute<br/>run request, safe errors"]
        G4["_service<br/>API client (cached)"]
        G5["_to_google_time<br/>datetime → '...Z'"]
    end
    Public --> Helpers
    Public --> G1
    Helpers --> G2
    G1 --> G5
    G1 --> G3
    G2 --> G3
    G3 --> G4
```

### Design decisions

| Decision | Why |
|---|---|
| **Two files: MCP layer vs. logic layer** | `google_calendar_tools.py` is plain Python returning dicts, so it can be tested and reused without MCP. `server.py` only describes and exposes the tools. |
| **`asyncio.to_thread` for Google calls** | `googleapiclient` is blocking. Running it on a worker thread keeps the server's event loop free to handle other messages. |
| **Calendar timezone, not UTC** | With UTC, an event at 2 am in Dhaka (UTC+6) would fall on the *previous* day. The timezone is read from Google once and cached. |
| **Errors returned as data** | A Google failure becomes `{"error": "..."}` so Claude can explain it to the user, while bad input raises a tool error so Claude can retry with a fixed argument. |
| **Never use `str(HttpError)`** | Google's error text includes the request URL, which contains `?key=...`. Only the status code and reason are returned. |
| **`singleEvents=True`** | Recurring events (for example a daily standup) are expanded into individual occurrences, so each day's list is correct. |
| **`@cache` on the client and timezone** | Both are created once per server run, which avoids repeated setup work and network calls. |

### Free-slot algorithm

```
working window:  09:00 ─────────────────────────────────────── 18:00
busy events:          [10:00──11:00]
                          [10:30────12:30]       [13:00─13:30]
merged busy:          [10:00──────────12:30]     [13:00─13:30]
free gaps:       [09:00─10:00]        [12:30-13:00]   [13:30─────18:00]
≥ 30 min?            ✅                  ✅                ✅
```

1. Build the window (`day_start`–`day_end`) in the calendar timezone. For today, the start moves forward to *now*, rounded up to the next 15 minutes.
2. Fetch the events in the window, skipping all-day events and events marked **Free**.
3. Sort the events by start time and walk through them with a cursor. Any gap between the cursor and the next event that is at least `duration_minutes` long is a free slot.

---

## Project structure

```
mcp-google-calender/
├── src/
│   ├── server.py                  # MCP server: tool registration, stdio transport
│   └── google_calendar_tools.py   # Google Calendar API + date/timezone + free-slot logic
├── test.py                        # end-to-end test: starts the server and calls every tool
├── pyproject.toml                 # dependencies + `mcp-google-calender` command
├── uv.lock                        # locked dependency versions
├── .env.example                   # template for your API key and calendar ID
└── .gitignore                     # keeps .env (secrets) out of git
```

**Tech stack:** Python 3.12, [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk), [google-api-python-client](https://github.com/googleapis/google-api-python-client), python-dotenv, [uv](https://docs.astral.sh/uv/)

---

## Setup

### 1. Prerequisites
- Python 3.12+
- [uv](https://docs.astral.sh/uv/getting-started/installation/)


### 4. Install and configure
```bash
git clone <this-repo-url>
cd mcp-google-calender
uv sync
cp .env.example .env
```
Edit `.env`:
```env
GOOGLE_PUBLIC_API_KEY=AIza...your-key...
CALENDAR_ID=xxxx@group.calendar.google.com
```

---

## Running

```bash
uv run mcp-google-calender      # start the MCP server (stdio). Clients usually start it for you
uv run mcp dev src/server.py    # open the MCP Inspector to try tools in the browser
uv run test.py                  # end-to-end test using today's date
uv run test.py 2026-12-25       # end-to-end test using a specific date
```

Example `test.py` output:
```
Tools: ['getMyCalendarDataByDate', 'getEventsInRange', 'searchEvents', 'getNextEvent', 'findFreeSlots']

getMyCalendarDataByDate(date='2026-12-01')
  -> {"meetings": ["Team sync at 2026-12-01T14:00:00+06:00"]}

findFreeSlots(date='2026-12-01', duration_minutes=60)
  -> {"date": "2026-12-01", "timezone": "Asia/Dhaka", "free_slots": ["09:00-14:00", "15:00-18:00"]}

getMyCalendarDataByDate(date='not-a-date')
  ERROR: Error executing tool getMyCalendarDataByDate: Invalid date 'not-a-date'. ...
```

---

## Connect to Claude

Replace `/path/to/mcp-google-calender` with the absolute path to this folder.

**Claude Code**
```bash
claude mcp add google-calendar -- uv --directory /path/to/mcp-google-calender run mcp-google-calender
```

**Claude Desktop**: add this to `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "google-calendar": {
      "command": "uv",
      "args": ["--directory", "/path/to/mcp-google-calender", "run", "mcp-google-calender"]
    }
  }
}
```

Restart the client, then try asking:
- *"What's on my calendar today?"*
- *"Show me everything this week."*
- *"When is my dentist appointment?"*
- *"What's my next meeting?"*
- *"Find me a free 45-minute slot tomorrow afternoon."*

---

## Security

- `.env` is in `.gitignore`. Never commit your API key.
- The API key is never included in tool output or error messages.
- Restrict the key to the Google Calendar API in Cloud Console.
- The server is **read-only**. It can't create, change, or delete events.

---

## Limitations

- Works only with **public** calendars, because API keys can't read private calendars.
- Read-only: creating or updating events would need OAuth.
- Results are capped: 10 events per day or search, and 50 per range.
- Events are returned as `"<title> at <start>"` strings. They don't include end time, location, or attendees.

## Roadmap

- [ ] OAuth support for private calendars, plus `createEvent` / `updateEvent` / `deleteEvent`
- [ ] Structured event output (end time, location, Meet link, attendees)
- [ ] MCP **resources** (`calendar://today`) and **prompts** ("Plan my day")
- [ ] Unit tests with a mocked Google API, plus GitHub Actions CI
- [ ] Publish to PyPI so it can be run with `uvx`
