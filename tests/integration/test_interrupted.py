"""A request that fails half-way: what is stored afterwards, and whether the answer tells the truth about it."""

from __future__ import annotations

from typing import Any

import niquests.exceptions as net
import pytest
from caldav.davclient import DAVClient
from caldav.lib import error as dav_error

from .conftest import count_events, ics, raw, timed, titles

WINDOW = {"start": "2026-11-26", "end": "2027-01-31"}


@pytest.fixture
def interrupt(monkeypatch):
    """Make the n-th request with a method fail: ``lost`` after the server did it, otherwise before."""

    def arm(method: str, nth: int = 1, *, lost: bool = False, also_from: str | None = None) -> None:
        real, seen, failed = DAVClient.request, [0], [False]

        def request(self: Any, url: str, verb: str = "GET", *args: Any, **kwargs: Any) -> Any:
            if failed[0] and also_from and verb == also_from:
                raise net.ConnectionError("down")
            if verb == method:
                seen[0] += 1
                if seen[0] == nth:
                    failed[0] = True
                    if lost:
                        real(self, url, verb, *args, **kwargs)
                        raise net.ReadTimeout("the answer was lost")
                    raise dav_error.DAVError(url=url, reason="Internal Server Error")
            return real(self, url, verb, *args, **kwargs)

        monkeypatch.setattr(DAVClient, "request", request)

    return arm


@pytest.fixture
def series(cal):
    cal.save_event(ics(timed("w", "Weekly", "20261130T100000", "20261130T110000", "RRULE:FREQ=WEEKLY;COUNT=4")))
    return cal


SPLIT = {"uid": "w", "scope": "this_and_future", "instance": "2026-12-14", "summary": "Later"}


class TestCreate:
    def test_a_retry_after_a_lost_answer_does_not_create_a_second_event(self, agent, cal, interrupt):
        args = {"summary": "Gym", "start": "2026-11-30T10:00", "calendar": cal.id}
        interrupt("PUT", lost=True)
        assert "in time" in agent.fails("caldav_create_event", **args)
        assert agent.call("caldav_create_event", **args)["created"] is False
        assert count_events(cal) == 1


class TestSplit:
    def test_a_refused_second_write_removes_the_new_series_again(self, agent, series, interrupt):
        before = raw(series, "w")
        interrupt("PUT", 2)
        assert "nothing changed" in agent.fails("caldav_update_event", **SPLIT)
        assert count_events(series) == 1 and raw(series, "w") == before

    def test_a_second_write_that_took_effect_unheard_loses_no_occurrence(self, agent, series, interrupt):
        interrupt("PUT", 2, lost=True)
        assert agent.call("caldav_update_event", **SPLIT)["updated"] is True
        assert titles(agent.call("caldav_get_events", **WINDOW)) == ["Weekly", "Weekly", "Later", "Later"]

    def test_when_the_outcome_cannot_be_checked_nothing_is_removed(self, agent, series, interrupt, monkeypatch):
        interrupt("PUT", 2, lost=True, also_from="REPORT")
        message = agent.fails("caldav_update_event", **SPLIT)
        assert "could not be checked" in message and "nothing changed" not in message
        monkeypatch.undo()
        assert titles(agent.call("caldav_get_events", **WINDOW)) == ["Weekly", "Weekly", "Later", "Later"]


class TestCopyInsteadOfMove:
    @pytest.fixture
    def target(self, cal, make_calendar, monkeypatch):
        cal.save_event(ics(timed("m", "M", "20261130T100000", "20261130T110000")))
        real = DAVClient.request

        def no_move(self: Any, url: str, verb: str = "GET", *args: Any, **kwargs: Any) -> Any:
            if verb == "MOVE":
                raise dav_error.AuthorizationError(url=url, reason="Forbidden", status=403)
            return real(self, url, verb, *args, **kwargs)

        monkeypatch.setattr(DAVClient, "request", no_move)
        return make_calendar()

    def test_a_delete_that_took_effect_unheard_does_not_lose_the_event(self, agent, cal, target, interrupt):
        interrupt("DELETE", lost=True)
        assert agent.call("caldav_move_event", uid="m", target_calendar=target.id)["moved"] is True
        assert count_events(cal) == 0 and count_events(target) == 1

    def test_when_the_outcome_cannot_be_checked_the_copy_stays(self, agent, cal, target, interrupt, monkeypatch):
        interrupt("DELETE", lost=True, also_from="REPORT")
        assert "could not be checked" in agent.fails("caldav_move_event", uid="m", target_calendar=target.id)
        monkeypatch.undo()
        assert count_events(target) == 1


class TestOneCalendarFails:
    @pytest.fixture
    def broken(self, cal, make_calendar, monkeypatch):
        cal.save_event(ics(timed("ok", "Dentist", "20261126T100000", "20261126T110000")))
        bad = make_calendar("broken")
        real = DAVClient.request

        def request(self: Any, url: str, verb: str = "GET", *args: Any, **kwargs: Any) -> Any:
            if verb == "REPORT" and str(bad.url) in str(url):
                raise dav_error.ReportError("boom")
            return real(self, url, verb, *args, **kwargs)

        monkeypatch.setattr(DAVClient, "request", request)

    @pytest.mark.parametrize(
        ("tool", "args"),
        [
            ("caldav_get_events", {"start": "2026-11-26"}),
            ("caldav_search_events", {"query": "dentist"}),
            ("caldav_get_freebusy", {"start": "2026-11-26"}),
        ],
    )
    def test_the_rest_is_answered_and_the_gap_is_named(self, agent, broken, tool, args):
        answer = agent.call(tool, **args)
        assert "Dentist" in str(answer.get("events") or answer.get("busy"))
        assert [e["calendar"] for e in answer["errors"]] == ["broken"]
        assert any("INCOMPLETE" in n for n in answer["notes"])

    def test_an_event_is_not_reported_missing_when_a_calendar_could_not_be_searched(self, agent, broken):
        assert "No event with that UID" not in agent.fails("caldav_get_event_by_uid", uid="nowhere")
