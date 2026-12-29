# Changelog

## [0.6.1](https://github.com/stkr22/caldav-mcp/compare/v0.6.0...v0.6.1) (2026-12-29)


### Bug Fixes

* no lost events or false empty calendars when the server fails; pydantic-settings, src layout, patch-only pins ([#13](https://github.com/stkr22/caldav-mcp/issues/13)) ([4be05f3](https://github.com/stkr22/caldav-mcp/commit/4be05f39ea2b414fe24c99f9a8001d568ecf97c1))

## [0.6.0](https://github.com/stkr22/caldav-mcp/compare/v0.5.0...v0.6.0) (2026-12-28)


### Features

* run on the official MCP SDK instead of FastMCP ([83ac0a7](https://github.com/stkr22/caldav-mcp/commit/83ac0a7109fda4e209ca36449ee9cbf920971734))
* run on the official MCP SDK instead of FastMCP ([5bc4e78](https://github.com/stkr22/caldav-mcp/commit/5bc4e78509a16b0fe55a97fd3b4e960ed3c14cab))

## 0.5.0 - 2026-12-22

### Added
- `caldav_create_event` and `caldav_update_event` refuse a start that the repeat rule does not include (moving a
  `BYDAY=MO` series to a Tuesday left it on Mondays, plus one stray Tuesday); the error names the first matching date.
- Notes: changed occurrences that keep their own values after a series edit, conflict checks that covered only the
  first occurrence or missed a calendar, and unreadable events in `caldav_get_freebusy`.

### Changed
- `include` on `caldav_get_events` and `caldav_search_events` no longer accepts `rrule` and `etag`: a listing never
  had them and left them out silently. `caldav_get_event_by_uid` gives both.
- A repeating series with exceptions or an UNTIL date cannot be switched between all-day and timed.
- Dependencies, container base images and CI actions updated.

### Fixed
- Moving an event keeps the time zone it is stored in; a series from another zone was re-anchored to the server's,
  which shifted it by an hour between clock changes and detached its exceptions.
- `UNTIL=20261231` on a timed event includes that day; an UNTIL before the start is refused.
- Changed occurrences that a new rule no longer covers are removed (and named) instead of staying in the calendar.
- Rule numbers such as `INTERVAL=0` or `BYMONTHDAY=45` are refused.
- A compact date (`20261130`) in a write means the day, not midnight.
- Searching one field for text such as "strasse" finds "Straße", as searching all fields already did.
- Identical creates sent at the same moment make one event.
- Adding an attendee who is already there writes nothing; attendee changes and occurrence deletions update
  LAST-MODIFIED.
- A server that answers MOVE with 403 gets the copy-and-delete fallback.
- Dates such as `9999-12-31` and absurd durations give a clear error instead of an internal one.
- Repeat rules are sanitised like other event text; variation-selector characters are removed, and Unicode line
  separators can no longer start a line without its datamark.

## 0.4.0 - 2026-12-22

### Added
- `series.next_occurrence` on `caldav_get_event_by_uid`.

### Changed
- `scope='series'` with a `start` on a later occurrence's date is refused instead of dropping the earlier ones.
- The single-event text block carries the description once, inside the fence; `structuredContent` is unchanged.
- A cut answer keeps as many entries as fit (before, the list was halved until it fit).
- The truncation note reads "`limit` kept N of M matching events".

### Fixed
- A stored invitation without its series no longer makes `caldav_create_event` fail, and can be deleted
  (`scope='series'`) or moved.
- Retrying a repeating create no longer duplicates it; a series is no longer mistaken for a one-off with the same
  time; `check_conflicts=false` keeps the duplicate protection.
- `this_and_future` handles extra dates (RDATE), does not lengthen a rule that had already ended, and keeps UNTIL.
- Moving a series moves its extra dates and UNTIL with it.
- Removing the repeat rule removes changed and extra occurrences, and says which.
- Attendee changes apply to changed occurrences too.
- Durations across the autumn clock change have the requested length.
- STATUS and attendee status outside the iCalendar values are dropped; hidden characters are stripped from uids;
  injection flags cover uid, categories and organizer.
- `count` matches the events returned when an answer is cut.
- A query no longer returns occurrences outside its range for series without a repeat rule.
- `caldav_get_event_by_uid` reports `recurring` and `series` for events that repeat through extra dates (RDATE, now
  listed as `extra_dates`) or changed occurrences without a repeat rule, and says that changes need `scope`.
- `caldav_get_events` and `caldav_search_events` mark the base event of such a series `recurring` too.
- Deleting a changed occurrence of a series without a repeat rule no longer hides the base event.

## 0.3.1 - 2026-11-29

### Added
- `caldav_create_event` reports `similar`: events in the target calendar with the same start, end and repeat rule
  under any title, each with its `created` time. `conflicts` and `similar` both list what already existed at create
  time, including events another client created at the same moment; nothing is rejected.
- `created`, `last_modified` and `dtstamp` (UTC) on `caldav_get_event_by_uid`, and `created`/`last_modified` as
  `include` options on `caldav_get_events` and `caldav_search_events`. New events now carry CREATED and LAST-MODIFIED.

### Changed
- A uid is accepted with or without the `@caldav-mcp` suffix, by every tool that takes one.
- `caldav_search_events` with neither `query` nor `where` lists the range (and says so) instead of failing.

## 0.3.0

A rewrite for an LLM agent doing everyday calendar work. **Breaking**; see "Migrating" below.

### Added
- Relative and flexible dates for reads (`today`, `tomorrow`, `this_weekend`, `last_month`, `next_14_days`, weekday
  names), a configurable week start, inclusive date-only ends, and an echo of the exact range and the current time in
  every answer.
- `caldav_search_events`: several words, per-field conditions, `all`/`any`/`none`, ordering, a time range, server-side
  narrowing where the server provably agrees (re-checked locally), and an account of where matching happened.
- `scope` (`series`, `instance`, `this_and_future`) for changing and deleting repeating events; required, never guessed.
- Conditional writes (ETag / `If-Match`), idempotent create, overlap report on create, `clear` for removing fields,
  reminders, categories, all-day events and repeat rules on create and update.
- `CALDAV_ALLOW_TOOLS` / `CALDAV_DENY_TOOLS` (names, one `prefix*`, or `essential`); unknown names stop the server.
- Untrusted-text handling: invisible characters, auto-fetch markup, injection-shape flags, fenced single events.
- `GET /health`; `caldav-mcp-probe` (read-only capability report that prints no event content).
- Integration tests against real Radicale; CI starts one.

### Changed
- Reads cover **all calendars** unless some are named (before, the first calendar only, silently).
- Answers are one compact JSON object (`untrusted`, `source`, ...) instead of `{status, message, data}`; failures are
  `isError` tool errors with actionable text. Long answers are cut to 60 kB by whole events, with a note.
- `caldav_get_freebusy` returns merged busy blocks, free gaps and `available` (before, a list of events).
- `caldav_move_event` keeps the event's uid and uses WebDAV `MOVE` (before, a copy with a new uid).
- Updating no longer destroys moved or cancelled occurrences of a repeating event.
- The API key is required to start and checked before any MCP request, `tools/list` included; the rate limiter uses
  the TCP peer instead of a header nobody could set.
- Python 3.15, FastMCP 4, python-caldav 3.7, icalendar 7.3; `Containerfile` on Debian trixie; no compose file.

### Removed
- Tools: `caldav_get_today_events`, `caldav_get_week_events` (use `start="today"` / `"this_week"`),
  `caldav_list_attendees` (attendees are in `caldav_get_event_by_uid`).
- Header mode (`X-Caldav-*`), "pro" mode (`DB_CONFIG_ENABLED`, SQLite store, `caldav-mcp-config` CLI, credential
  encryption, multi-remote fan-out, dotted addressing), `CALDAV_MCP_LOG_FORMAT`, `server.py`.
- Parameters: `attendees` and `priority` on create (invitations are a separate, deliberate step); empty strings meaning
  "unchanged" on update.

### Fixed
- Unknown UID answered "Internal error" instead of not found.
- An unknown or unavailable time zone silently became UTC (it is now a startup error, and `tzdata` ships with the image).
- A mistyped `CALDAV_MCP_CALDAV_VERIFY_SSL` could disable certificate verification.
- Search downloaded every event and ignored recurrence; the date and time handling had inclusive/exclusive ambiguities.

### Migrating
New settings: `CALDAV_ALLOW_TOOLS`, `CALDAV_DENY_TOOLS`, `CALDAV_MCP_ALLOW_NO_AUTH`, `CALDAV_MCP_TRUST_PROXY`,
`CALDAV_ALLOW_PLAINTEXT`, `CALDAV_DEFAULT_CALENDAR`, `CALDAV_MAX_EVENTS`, `CALDAV_WEEK_START`,
`CALDAV_TIMEOUT_SECONDS`. Update tool allow-lists in clients: drop the three removed tools. Parameter names changed
(`calendar_name` is `calendars` on reads and `calendar` elsewhere); see `docs/tools.md`.
