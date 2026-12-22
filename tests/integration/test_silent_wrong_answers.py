"""Writes and reads that used to succeed while doing, or saying, something else than what was asked."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from caldav.lib import error as dav_error

from .conftest import Agent, count_events, ics, raw, stored, timed, titles, vevent

WINDOW = {"start": "2026-11-26", "end": "2027-01-31"}


def starts(agent: Agent, **window: str) -> list[str]:
    return [e["start"] for e in agent.call("caldav_get_events", **(window or WINDOW))["events"]]


def monday_series(cal: Any, *changed: str, rule: str = "FREQ=WEEKLY;BYDAY=MO;COUNT=4") -> None:
    cal.save_event(ics(timed("mon", "Weekly", "20261130T100000", "20261130T110000", f"RRULE:{rule}"), *changed))


def special(day: str = "20261214") -> str:
    rid = f"RECURRENCE-ID;TZID=Europe/Berlin:{day}T100000"
    return timed("mon", "Special", f"{day}T120000", f"{day}T130000", rid)


class TestRuleAndStartAgree:
    def test_moving_a_monday_series_to_tuesday_needs_the_matching_rule(self, agent, cal):
        monday_series(cal, special())
        before = raw(cal, "mon")
        message = agent.fails("caldav_update_event", uid="mon", scope="series", start="2026-12-01T10:00")
        assert "BYDAY=MO" in message and "rrule" in message
        assert raw(cal, "mon") == before

    def test_with_the_matching_rule_the_whole_series_moves(self, agent, cal):
        monday_series(cal, special())
        agent.call(
            "caldav_update_event",
            uid="mon",
            scope="series",
            start="2026-12-01T10:00",
            rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        )
        assert starts(agent) == [
            "2026-12-01T10:00+01:00",
            "2026-12-08T10:00+01:00",
            "2026-12-14T12:00+01:00",
            "2026-12-22T10:00+01:00",
        ]

    def test_this_and_future_is_checked_too(self, agent, cal):
        monday_series(cal)
        args = {"uid": "mon", "scope": "this_and_future", "instance": "2026-12-14", "start": "2026-12-15T10:00"}
        assert "rrule" in agent.fails("caldav_update_event", **args)
        agent.call("caldav_update_event", **args, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=2")
        assert [s[:10] for s in starts(agent)] == ["2026-11-30", "2026-12-07", "2026-12-15", "2026-12-22"]

    def test_creating_with_a_start_off_the_rule_names_the_first_date_on_it(self, agent, cal):
        args = {"summary": "Gym", "rrule": "FREQ=WEEKLY;BYDAY=MO;COUNT=3", "calendar": cal.id}
        assert "2026-11-30" in agent.fails("caldav_create_event", start="2026-11-26T18:00", **args)
        assert count_events(cal) == 0

    def test_a_stored_series_that_never_agreed_can_still_change_its_time(self, agent, cal):
        monday_series(cal, rule="FREQ=WEEKLY;BYDAY=TU;COUNT=2")
        agent.call("caldav_update_event", uid="mon", scope="series", start="2026-11-30T11:00")
        assert starts(agent)[0] == "2026-11-30T11:00+01:00"


class TestRuleEnd:
    def test_a_date_until_includes_that_day_and_a_retry_creates_nothing(self, agent, cal):
        args = {"summary": "Gym", "start": "2026-11-30T10:00", "rrule": "FREQ=WEEKLY;UNTIL=20261214"}
        assert agent.call("caldav_create_event", calendar=cal.id, **args)["created"] is True
        assert [s[:10] for s in starts(agent)] == ["2026-11-30", "2026-12-07", "2026-12-14"]
        assert agent.call("caldav_create_event", calendar=cal.id, **args)["created"] is False

    def test_an_until_before_the_start_is_refused(self, agent, cal):
        rule = "FREQ=WEEKLY;UNTIL=20250101"
        args = {"summary": "Gym", "start": "2026-11-30T10:00", "rrule": rule, "calendar": cal.id}
        assert "UNTIL" in agent.fails("caldav_create_event", **args)

    def test_changed_occurrences_beyond_a_new_rule_go_and_are_named(self, agent, cal):
        monday_series(cal, special("20261221"))
        answer = agent.call(
            "caldav_update_event", uid="mon", scope="series", rrule="FREQ=WEEKLY;BYDAY=MO;UNTIL=20261207"
        )
        assert [s[:10] for s in starts(agent)] == ["2026-11-30", "2026-12-07"]
        assert any("2026-12-21" in n for n in answer["notes"])


class TestSeriesEdits:
    def test_moving_a_series_keeps_its_own_time_zone_and_exceptions(self, agent, cal):
        zone = "TZID=America/New_York"
        lines = [f"DTSTART;{zone}:20270301T100000", f"DTEND;{zone}:20270301T110000", "RRULE:FREQ=WEEKLY;COUNT=4"]
        cal.save_event(ics(vevent("ny", "NY call", *lines, f"EXDATE;{zone}:20270308T100000")))
        agent.call("caldav_update_event", uid="ny", scope="series", start="2027-03-01T17:00")
        # The US changes its clocks on 14 March, Europe on 28 March.
        assert starts(agent, start="2027-02-20", end="2027-04-20") == [
            "2027-03-01T17:00+01:00",
            "2027-03-15T16:00+01:00",
            "2027-03-22T16:00+01:00",
        ]

    def test_a_series_with_exceptions_cannot_silently_become_all_day(self, agent, cal):
        monday_series(cal, special())
        assert "all-day" in agent.fails("caldav_update_event", uid="mon", scope="series", start="2026-11-30")

    def test_occurrences_that_keep_their_own_values_are_named(self, agent, cal):
        monday_series(cal, special())
        answer = agent.call("caldav_update_event", uid="mon", scope="series", summary="Renamed")
        assert titles(agent.call("caldav_get_events", **WINDOW)).count("Special") == 1
        assert any("2026-12-14T10:00+01:00" in n and "instance" in n for n in answer["notes"])


class TestConflictCheck:
    def test_a_repeating_event_says_only_its_first_occurrence_was_checked(self, agent, cal):
        args = {"summary": "Gym", "start": "2026-11-30T10:00", "calendar": cal.id}
        answer = agent.call("caldav_create_event", rrule="FREQ=WEEKLY;COUNT=3", **args)
        assert any("first occurrence" in n for n in answer["notes"])

    def test_a_calendar_that_could_not_be_checked_is_reported(self, agent, cal, make_calendar, monkeypatch):
        from caldav_mcp import engine  # noqa: PLC0415

        make_calendar("broken")
        real = engine.CalDAVSearcher.search

        def search(self: Any, calendar: Any, *args: Any, **kwargs: Any) -> Any:
            if calendar.get_display_name() == "broken":
                raise dav_error.ReportError("boom")
            return real(self, calendar, *args, **kwargs)

        monkeypatch.setattr(engine.CalDAVSearcher, "search", search)
        answer = agent.call("caldav_create_event", summary="Gym", start="2026-11-30T10:00", calendar=cal.id)
        assert any("INCOMPLETE" in n and "broken" in n for n in answer["notes"])

    def test_identical_creates_at_the_same_moment_make_one_event(self, agent, cal):
        args = {"summary": "Gym", "start": "2026-11-30T10:00", "calendar": cal.id}
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(lambda _: agent.call("caldav_create_event", **args), range(4)))
        assert sorted(a["created"] for a in answers) == [False, False, False, True]
        assert count_events(cal) == 1


class TestAttendees:
    def test_adding_someone_already_there_writes_nothing(self, agent, cal, monkeypatch):
        cal.save_event(ics(timed("a", "A", "20261130T100000", "20261130T110000", "ATTENDEE:mailto:x@example.com")))
        from caldav.calendarobjectresource import Event  # noqa: PLC0415

        monkeypatch.setattr(Event, "save", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("wrote")))
        answer = agent.call("caldav_add_attendee", uid="a", email="x@example.com")
        assert any("nothing changed" in n for n in answer["notes"]) and len(answer["attendees"]) == 1

    def test_changes_update_last_modified(self, agent, cal):
        old = "LAST-MODIFIED:20260101T000000Z"
        cal.save_event(ics(timed("a", "A", "20261130T100000", "20261130T110000", old)))
        agent.call("caldav_add_attendee", uid="a", email="x@example.com")
        assert stored(cal, "a").walk("VEVENT")[0]["last-modified"].dt.isoformat() == "2026-11-25T14:30:00+00:00"

    def test_deleting_an_occurrence_updates_last_modified(self, agent, cal):
        monday_series(cal)
        agent.call("caldav_delete_event", uid="mon", scope="instance", instance="2026-12-14")
        assert stored(cal, "mon").walk("VEVENT")[0]["last-modified"].dt.isoformat() == "2026-11-25T14:30:00+00:00"


class TestReads:
    def test_folded_text_is_found_in_one_field_too(self, agent, cal):
        cal.save_event(ics(timed("s", "Party", "20261203T100000", "20261203T110000", "LOCATION:Hauptstra\u00dfe 5")))
        for word in ("hauptstrasse", "hauptstras"):
            assert titles(agent.call("caldav_search_events", query=word, fields=["location"])) == ["Party"]

    def test_fields_a_listing_cannot_give_are_refused_not_missing(self, agent, seeded):
        message = agent.fails("caldav_get_events", include=["rrule"])
        assert "caldav_get_event_by_uid" in message
        assert agent.call("caldav_get_events", include=["all"])

    def test_an_open_ended_date_is_a_clear_error(self, agent, cal):
        for end in ("9999-12-31", "9999-12-31T23:59"):
            assert "Internal" not in agent.fails("caldav_get_events", start="today", end=end)

    def test_unreadable_events_are_mentioned_in_free_busy(self, agent, cal, monkeypatch):
        from caldav_mcp import engine  # noqa: PLC0415

        cal.save_event(ics(timed("a", "A", "20261130T100000", "20261130T110000")))
        monkeypatch.setattr(engine, "view_from_component", lambda *_a, **_k: None)
        answer = agent.call("caldav_get_freebusy", start="2026-11-30")
        assert any("could not be read" in n for n in answer["notes"])


class TestInputs:
    def test_a_compact_date_is_all_day_like_a_dashed_one(self, agent, cal):
        answer = agent.call("caldav_create_event", summary="Trip", start="20261130", calendar=cal.id)
        assert answer["event"]["all_day"] is True

    def test_an_absurd_duration_is_a_clear_error(self, agent, cal):
        cal.save_event(ics(timed("a", "A", "20261130T100000", "20261130T110000")))
        assert "duration_minutes" in agent.fails("caldav_update_event", uid="a", duration_minutes=10**15)


def test_a_forbidden_move_falls_back_to_copy_and_delete(agent, cal, make_calendar, monkeypatch):
    target = make_calendar()
    cal.save_event(ics(timed("m", "M", "20261130T100000", "20261130T110000")))
    from caldav.davclient import DAVClient  # noqa: PLC0415

    real = DAVClient.request

    def request(self: Any, url: str, method: str = "GET", *args: Any, **kwargs: Any) -> Any:
        if method == "MOVE":
            raise dav_error.AuthorizationError(url=url, reason="Forbidden", status=403)
        return real(self, url, method, *args, **kwargs)

    monkeypatch.setattr(DAVClient, "request", request)
    answer = agent.call("caldav_move_event", uid="m", target_calendar=target.id)
    assert answer["method"].startswith("copy") and count_events(cal) == 0 and count_events(target) == 1
