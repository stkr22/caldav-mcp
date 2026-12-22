"""Editing events and their recurrences, as pure functions over icalendar objects.

A stored event is one *resource* holding a **master** VEVENT and zero or more
**overrides** (components sharing the UID, each with a RECURRENCE-ID naming the
occurrence it replaces). Every function here takes the whole ``Calendar`` and
keeps every component it does not mean to change, because the old
read-the-first-component-and-write-it-back approach silently destroyed overrides.

Scopes, and what each does to the resource:

* ``series`` - change the master. If its start moves, the RECURRENCE-IDs and
  EXDATEs of existing exceptions move with it, so they keep pointing at the
  occurrences they were about.
* ``instance`` - change (or create) the override for one occurrence; delete adds
  an EXDATE for it so it does not regenerate.
* ``this_and_future`` - end the old series just before the occurrence (UNTIL; a
  COUNT becomes the number of occurrences left) and start a **new series** (new
  UID) from it, carrying along the exceptions that lie in the future.

Wall-clock arithmetic is deliberate where a human thinks in wall-clock ("the same
time next week"); real elapsed time (via UTC) is used for durations.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

import recurring_ical_events
from dateutil.rrule import rrulestr
from icalendar import Alarm, Calendar, Event, vPeriod, vRecur

from caldav_mcp.constants import ICAL_VERSION, PRODID, UID_DOMAIN
from caldav_mcp.errors import ToolInputError
from caldav_mcp.events import format_value
from caldav_mcp.inputs import check_span, is_all_day, midnight, shifted
from caldav_mcp.sanitize import quoted

SCOPES = ("series", "instance", "this_and_future")
CLEARABLE = ("location", "description", "categories", "reminders", "rrule")
_NEIGHBOURS = 5
_SECOND = timedelta(seconds=1)
_RULE_SEARCH = timedelta(days=366)


@dataclass
class Edits:
    """What an update wants changed. ``None`` means "leave as is"."""

    summary: str | None = None
    location: str | None = None
    description: str | None = None
    categories: list[str] | None = None
    reminders: list[int] | None = None
    rrule: str | None = None
    start: date | datetime | None = None
    #: Exclusive end, already resolved from a requested ``end`` (see ``inputs.end_exclusive``).
    end: date | datetime | None = None
    duration_minutes: int | None = None
    clear: frozenset[str] = field(default_factory=frozenset)

    def touches_time(self) -> bool:
        """Whether the edit moves or resizes the event."""
        return self.start is not None or self.end is not None or self.duration_minutes is not None


# --- reading the structure of a resource -------------------------------------------------------------------------


def events_of(cal: Calendar) -> list[Event]:
    """Return the VEVENTs of a resource."""
    return [c for c in cal.subcomponents if isinstance(c, Event)]


def parts(cal: Calendar) -> tuple[Event | None, list[Event]]:
    """Return the master, if the resource has one, and the overrides."""
    comps = events_of(cal)
    master = next((c for c in comps if c.get("recurrence-id") is None), None)
    return master, [c for c in comps if c.get("recurrence-id") is not None]


def split(cal: Calendar) -> tuple[Event, list[Event]]:
    """Return the master and the overrides; a resource without a master is refused."""
    master, overrides = parts(cal)
    if master is None:
        raise ToolInputError("That event consists only of modified occurrences, with no series to change.")
    return master, overrides


def is_recurring(master: Event | None, overrides: list[Event]) -> bool:
    """Whether the resource repeats (a rule, extra dates, or stored exceptions)."""
    return master is None or bool(master.get("rrule") is not None or master.get("rdate") is not None or overrides)


def instant(value: date | datetime, tz: tzinfo) -> datetime:
    """Return *value* as an aware UTC datetime for comparison (a date is local midnight)."""
    if isinstance(value, datetime):
        aware = value.replace(tzinfo=tz) if value.tzinfo is None else value
        return aware.astimezone(UTC)
    return midnight(value, tz).astimezone(UTC)


def rule_of(comp: Event) -> vRecur | None:
    """Return the component's RRULE, if it has one (icalendar types property values too loosely to index)."""
    value = comp.get("rrule")
    return value if isinstance(value, vRecur) else None


def rule_text(comp: Event) -> str:
    """Return the RRULE as text, or an empty string."""
    rule = rule_of(comp)
    return rule.to_ical().decode() if rule is not None else ""


def _rid(comp: Event) -> date | datetime:
    value: Any = comp["recurrence-id"]
    return value.dt  # type: ignore[no-any-return]


def occurrence_ids(cal: Calendar, around: date | datetime, tz: tzinfo, span_days: int = 400) -> list[date | datetime]:
    """Return the RECURRENCE-IDs of expanded occurrences near *around*, in order."""
    centre = instant(around, tz)
    lo, hi = centre - timedelta(days=span_days), centre + timedelta(days=span_days)
    found = recurring_ical_events.of(cal).between(lo, hi)
    return sorted((_rid(c) for c in found if c.get("recurrence-id") is not None), key=lambda v: instant(v, tz))


def resolve_instance(cal: Calendar, requested: date | datetime, tz: tzinfo) -> date | datetime:
    """Map what the caller said to the RECURRENCE-ID of exactly one real occurrence, or explain why not.

    A full date-time must name an occurrence's original start. A plain date is accepted when exactly one
    occurrence begins on that local day.
    """
    master, _ = split(cal)
    ids = occurrence_ids(cal, requested, tz)
    if is_all_day(requested) and isinstance(master.start, datetime):
        same_day = [i for i in ids if instant(i, tz).astimezone(tz).date() == requested]
        if len(same_day) == 1:
            return same_day[0]
        if len(same_day) > 1:
            listed = ", ".join(format_value(i, tz) for i in same_day)
            raise ToolInputError(f"{len(same_day)} occurrences start on {requested}; give the exact one: {listed}.")
    else:
        wanted = instant(requested, tz)
        for candidate in ids:
            if instant(candidate, tz) == wanted:
                return candidate
    nearest = sorted(ids, key=lambda v: abs(instant(v, tz) - instant(requested, tz)))[:_NEIGHBOURS]
    listed = ", ".join(format_value(i, tz) for i in sorted(nearest, key=lambda v: instant(v, tz))) or "none"
    raise ToolInputError(
        f"No occurrence of this event starts at {format_value(requested, tz)}. `instance` is an occurrence's "
        f"original start (its `recurrence_id` in caldav_get_events). Nearest occurrences: {listed}."
    )


def find_override(overrides: list[Event], rid: date | datetime, tz: tzinfo) -> Event | None:
    """Return the stored exception for the occurrence *rid*, if there is one."""
    return next((o for o in overrides if instant(_rid(o), tz) == instant(rid, tz)), None)


def occurrence_component(cal: Calendar, rid: date | datetime, tz: tzinfo) -> Event:
    """Return the VEVENT that describes occurrence *rid* as it actually is.

    The stored exception if the occurrence was changed, otherwise a copy of the master moved to
    *rid* with the master's length - never the master's own start and end, which belong to the first
    occurrence.
    """
    master, overrides = split(cal)
    found = find_override(overrides, rid, tz)
    if found is not None:
        return found
    occurrence = copy.deepcopy(master)
    for name in ("rrule", "rdate", "exrule", "exdate", "dtstart", "dtend", "duration"):
        occurrence.pop(name, None)
    occurrence.add("dtstart", rid)
    occurrence.add("dtend", shifted(rid, _elapsed(master.start, master.end), tz))
    occurrence.add("recurrence-id", rid)
    return occurrence


# --- applying edits to one component -----------------------------------------------------------------------------


def _elapsed(start: date | datetime, end: date | datetime) -> timedelta:
    if isinstance(start, datetime) and isinstance(end, datetime):
        return instant(end, UTC) - instant(start, UTC)
    return end - start  # type: ignore[operator]


def _set(comp: Event, name: str, value: Any) -> None:
    comp.pop(name, None)
    comp.add(name, value)


def _replace_alarms(comp: Event, minutes: list[int]) -> None:
    comp.subcomponents[:] = [c for c in comp.subcomponents if getattr(c, "name", "") != "VALARM"]
    for before in minutes:
        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", "Reminder")
        alarm.add("trigger", timedelta(minutes=-before))
        comp.add_component(alarm)


def _in_zone_of(value: date | datetime, old: date | datetime) -> date | datetime:
    """Return *value* in the zone the event is kept in: a series follows the clock changes of its own zone."""
    if isinstance(value, datetime) and isinstance(old, datetime) and old.tzinfo is not None:
        return value.astimezone(old.tzinfo)
    return value


def _new_times(comp: Event, edits: Edits, tz: tzinfo) -> tuple[date | datetime, date | datetime]:
    old_start, old_end = comp.start, comp.end
    start = _in_zone_of(edits.start, old_start) if edits.start is not None else old_start
    if edits.end is not None:
        end = _in_zone_of(edits.end, old_start)
    elif edits.duration_minutes is not None:
        if is_all_day(start):
            raise ToolInputError("An all-day event has no duration; give a date-only `end` for its last day.")
        end = shifted(start, timedelta(minutes=edits.duration_minutes), tz)
    elif is_all_day(start) == is_all_day(old_start):
        end = shifted(start, _elapsed(old_start, old_end), tz)  # moving keeps the length
    else:
        end = start + (timedelta(days=1) if is_all_day(start) else timedelta(hours=1))  # type: ignore[operator]
    check_span(start, end)
    return start, end


def _wall(value: date | datetime) -> datetime:
    return value.replace(tzinfo=None) if isinstance(value, datetime) else datetime.combine(value, datetime.min.time())


def _first_on_rule(comp: Event) -> datetime | None:
    """Return the first wall-clock time within a year of the start that the rule gives, its end ignored."""
    wall = _wall(comp.start)
    endless = vRecur({k: v for k, v in (rule_of(comp) or {}).items() if k.upper() not in ("COUNT", "UNTIL")})
    endless["UNTIL"] = [wall + _RULE_SEARCH]
    return next(iter(rrulestr(f"RRULE:{endless.to_ical().decode()}", dtstart=wall)), None)


def _check_starts_on_rule(comp: Event) -> None:
    """Refuse a start the rule does not give: it would be a stray extra occurrence next to the rule's own."""
    first = _first_on_rule(comp)
    if first == _wall(comp.start):
        return
    hint = f" The first date it gives from then on is {first:%A %Y-%m-%d}." if first else ""
    raise ToolInputError(
        f"The repeat rule ({quoted(rule_text(comp))}) does not include the start, {comp.start:%A %Y-%m-%d}, so nothing "
        f"was written.{hint} Give a `start` on the rule, or an `rrule` that matches the start."
    )


def _fit_until(comp: Event, tz: tzinfo) -> None:
    """Write a requested UNTIL in the form the start calls for; a plain date includes that whole day."""
    rule, start = rule_of(comp), comp.start
    if rule is None or "UNTIL" not in rule:
        return
    until: Any = rule["UNTIL"][0]
    if not isinstance(start, datetime):
        until = until.date() if isinstance(until, datetime) else until
    else:
        zone = start.tzinfo or tz
        if not isinstance(until, datetime):
            until = midnight(until + timedelta(days=1), zone) - _SECOND
        until = instant(until, zone)
        if start.tzinfo is None:
            until = until.astimezone(tz).replace(tzinfo=None)
    if instant(until, tz) < instant(start, tz):
        raise ToolInputError("The repeat rule's UNTIL is before the start, so the event would never take place.")
    rule["UNTIL"] = [until]


def apply_edits(comp: Event, edits: Edits, tz: tzinfo, now: datetime) -> None:
    """Apply *edits* to one VEVENT in place."""
    # A stored series that never agreed with its own rule may still be moved.
    moves_rule = edits.start is not None and rule_of(comp) is not None and "rrule" not in edits.clear
    must_agree = edits.rrule is not None or (moves_rule and _first_on_rule(comp) == _wall(comp.start))
    if edits.touches_time():
        start, end = _new_times(comp, edits, tz)
        for name in ("dtstart", "dtend", "duration"):
            comp.pop(name, None)
        comp.add("dtstart", start)
        comp.add("dtend", end)
    for name in ("summary", "location", "description"):
        value = getattr(edits, name)
        if value is not None:
            _set(comp, name, value)
    if edits.categories is not None:
        _set(comp, "categories", edits.categories)
    if edits.reminders is not None:
        _replace_alarms(comp, edits.reminders)
    if edits.rrule is not None:
        _set(comp, "rrule", vRecur.from_ical(edits.rrule))
        _fit_until(comp, tz)
    if must_agree:
        _check_starts_on_rule(comp)
    for name in edits.clear:
        if name == "reminders":
            _replace_alarms(comp, [])
        else:
            comp.pop(name, None)
    touch(comp, now)


def touch(comp: Event, now: datetime) -> None:
    """Record that the component was changed."""
    stamp = now.astimezone(UTC)
    _set(comp, "dtstamp", stamp)
    _set(comp, "last-modified", stamp)
    if comp.get("sequence") is not None:
        _set(comp, "sequence", int(str(comp["sequence"])) + 1)


# --- moving the references to occurrences ------------------------------------------------------------------------


def _wall_shift(value: date | datetime, delta: timedelta) -> date | datetime:
    if isinstance(value, datetime):
        return (value.replace(tzinfo=None) + delta).replace(tzinfo=value.tzinfo)
    return value + timedelta(days=delta.days)


def _wall_delta(old: date | datetime, new: date | datetime) -> timedelta:
    if isinstance(old, datetime) and isinstance(new, datetime):
        return new.replace(tzinfo=None) - old.replace(tzinfo=None)
    if isinstance(old, datetime) or isinstance(new, datetime):
        return timedelta(0)
    return new - old


def _exdates(comp: Event) -> list[date | datetime]:
    props = comp.get("exdate")
    props = props if isinstance(props, list) else [props] if props is not None else []
    return [d.dt for prop in props for d in prop.dts]


def _set_exdates(comp: Event, values: list[date | datetime]) -> None:
    comp.pop("exdate", None)
    for value in values:
        comp.add("exdate", value)


def _rdates(comp: Event) -> list[Any]:
    """Every extra date: a date, a date-time, or a ``(start, end or duration)`` period."""
    props = comp.get("rdate")
    props = props if isinstance(props, list) else [props] if props is not None else []
    return [
        value if (value := getattr(item, "dt", None)) is not None else (item.start, item.end)
        for prop in props
        for item in getattr(prop, "dts", [prop])
    ]


def _set_rdates(comp: Event, values: list[Any]) -> None:
    comp.pop("rdate", None)
    for value in values:
        if isinstance(value, tuple):
            comp.add("rdate", vPeriod(value), encode=False)
        else:
            comp.add("rdate", value)


def _starts_at(value: Any, tz: tzinfo) -> datetime:
    return instant(value[0] if isinstance(value, tuple) else value, tz)


def _shift_rdate(value: Any, delta: timedelta) -> Any:
    if not isinstance(value, tuple):
        return _wall_shift(value, delta)
    start, end = value
    return _wall_shift(start, delta), end if isinstance(end, timedelta) else _wall_shift(end, delta)


def _rule_starts(master: Event, since: date | datetime, tz: tzinfo) -> Any:
    """Yield the starts the RRULE alone produces from *since* on (extra and removed dates ignored)."""
    alone = copy.deepcopy(master)
    alone.pop("rdate", None)
    alone.pop("exdate", None)
    cal = Calendar()
    cal.add_component(alone)
    wanted = instant(since, tz)
    found: Any = recurring_ical_events.of(cal).after(since)
    return (c.start for c in found if instant(c.start, tz) >= wanted)


def second_start(master: Event, tz: tzinfo) -> date | datetime | None:
    """Return the rule's occurrence after the first one, if there is one."""
    first = instant(master.start, tz)
    return next((s for s in _rule_starts(master, master.start, tz) if instant(s, tz) > first), None)


def stop_repeating(cal: Calendar, tz: tzinfo) -> list[str]:
    """Drop what only makes sense with a rule, and return the dates of the occurrences that went with it."""
    master, overrides = split(cal)
    dropped = [*map(_rid, overrides), *_rdates(master)]
    for override in overrides:
        cal.subcomponents.remove(override)
    master.pop("rdate", None)
    master.pop("exdate", None)
    return _listed(dropped, tz)


def drop_orphans(cal: Calendar, tz: tzinfo) -> list[str]:
    """Drop the exceptions to occurrences a new rule no longer has (they would still show), and return their dates."""
    master, overrides = split(cal)
    extra = {_starts_at(v, tz) for v in _rdates(master)}
    orphans = []
    for override in overrides:
        rid = instant(_rid(override), tz)
        following = next(_rule_starts(master, _rid(override), tz), None)
        if rid not in extra and (following is None or instant(following, tz) != rid):
            orphans.append(override)
            cal.subcomponents.remove(override)
    return _listed(map(_rid, orphans), tz)


def exception_dates(cal: Calendar, tz: tzinfo) -> list[str]:
    """Return the original starts of the occurrences that have values of their own."""
    return _listed(map(_rid, parts(cal)[1]), tz)


def _listed(values: Iterable[Any], tz: tzinfo) -> list[str]:
    return [format_value(d.astimezone(tz), tz) for d in sorted({_starts_at(v, tz) for v in values})]


def _shift_until(comp: Event, delta: timedelta) -> None:
    """Move the rule's end with the occurrences; left in place, a later time would cut the last one off."""
    rule, start = rule_of(comp), comp.start
    if rule is None or "UNTIL" not in rule or not delta:
        return
    until: Any = rule["UNTIL"][0]
    if isinstance(until, datetime) and isinstance(start, datetime) and until.tzinfo and start.tzinfo:
        until = instant(_wall_shift(instant(until, UTC).astimezone(start.tzinfo), delta), UTC)
    else:
        until = _wall_shift(until, delta)
    moved = vRecur(dict(rule))
    moved["UNTIL"] = [until]
    _set(comp, "rrule", moved)


# --- scopes ------------------------------------------------------------------------------------------------------


def _check_kind_change(master: Event, overrides: list[Event], edits: Edits) -> None:
    """Refuse all-day <-> timed where exceptions or an UNTIL name occurrences by the old kind of start."""
    if edits.start is None or is_all_day(edits.start) == is_all_day(master.start):
        return
    ends_by_date = "UNTIL" in (rule_of(master) or {}) and edits.rrule is None and "rrule" not in edits.clear
    if overrides or master.get("exdate") is not None or master.get("rdate") is not None or ends_by_date:
        raise ToolInputError(
            "A series with changed, removed or extra occurrences, or an UNTIL date, cannot be switched between all-day "
            "and timed: those would no longer match. Keep the kind of start, or create a new series instead."
        )


def edit_series(cal: Calendar, edits: Edits, tz: tzinfo, now: datetime) -> None:
    """Change the whole series, keeping its exceptions pointed at the right occurrences."""
    master, overrides = split(cal)
    _check_kind_change(master, overrides, edits)
    old_start = master.start
    apply_edits(master, edits, tz, now)
    if edits.start is not None:
        delta = _wall_delta(old_start, master.start)
        for override in overrides:
            _set(override, "recurrence-id", _wall_shift(_rid(override), delta))
        _set_exdates(master, [_wall_shift(d, delta) for d in _exdates(master)])
        _set_rdates(master, [_shift_rdate(v, delta) for v in _rdates(master)])
        if edits.rrule is None:
            _shift_until(master, delta)


def edit_instance(cal: Calendar, rid: date | datetime, edits: Edits, tz: tzinfo, now: datetime) -> None:
    """Change one occurrence by editing or creating its override."""
    if edits.rrule is not None or "rrule" in edits.clear:
        raise ToolInputError(
            "A single occurrence cannot have its own recurrence rule; use scope 'series' or 'this_and_future'."
        )
    master, overrides = split(cal)
    override = find_override(overrides, rid, tz)
    if override is None:
        override = copy.deepcopy(master)
        for name in ("rrule", "rdate", "exrule", "exdate"):
            override.pop(name, None)
        _set(override, "recurrence-id", rid)
        for name in ("dtstart", "dtend", "duration"):
            override.pop(name, None)
        override.add("dtstart", rid)  # an unmodified occurrence starts exactly at its recurrence-id
        override.add("dtend", shifted(rid, _elapsed(master.start, master.end), tz))
        cal.add_component(override)
    apply_edits(override, edits, tz, now)


def exclude_instance(cal: Calendar, rid: date | datetime, tz: tzinfo) -> None:
    """Cancel one occurrence: drop its override, if any, and add an EXDATE so it does not regenerate.

    Without a rule or extra dates nothing regenerates, so no EXDATE is written (servers may then hide the
    base event itself), and the base event cannot be removed separately from the whole resource.
    """
    master, overrides = split(cal)
    override = find_override(overrides, rid, tz)
    if master.get("rrule") is None and master.get("rdate") is None:
        if override is None or instant(rid, tz) == instant(master.start, tz):
            raise ToolInputError(
                "That is the base event, which cannot be removed on its own; nothing was deleted. "
                "Use scope='series' to delete it together with its changed occurrences."
            )
        cal.subcomponents.remove(override)
        return
    if override is not None:
        cal.subcomponents.remove(override)
    if instant(rid, tz) not in {instant(d, tz) for d in _exdates(master)}:
        master.add("exdate", rid)


def _occurrences_before(master: Event, rid: date | datetime) -> int:
    start = master.start
    anchor = start if isinstance(start, datetime) else _wall(start)
    rule = rrulestr(f"RRULE:{rule_text(master)}", dtstart=anchor)
    limit = rid if isinstance(rid, datetime) else _wall(rid)
    if limit.tzinfo is None and anchor.tzinfo is not None:
        limit = limit.replace(tzinfo=anchor.tzinfo)
    return len(rule.between(anchor - _SECOND, limit, inc=False))


def _until_before(master: Event, rid: date | datetime, tz: tzinfo) -> date | datetime:
    start = master.start
    if not isinstance(start, datetime):
        return (rid.date() if isinstance(rid, datetime) else rid) - timedelta(days=1)
    if start.tzinfo is None:
        return _wall(rid) - _SECOND
    return instant(rid, tz) - _SECOND


def truncate_before(
    cal: Calendar, rid: date | datetime, tz: tzinfo
) -> tuple[int | None, list[Event], list[date | datetime], list[Any]]:
    """End the series just before *rid*.

    Returns the original COUNT-remaining basis ``(occurrences_before or None)``, then the overrides, EXDATEs and
    RDATEs that now belong to the future (all removed here).
    """
    master, overrides = split(cal)
    rule, rdates = rule_of(master), _rdates(master)
    if rule is None and not rdates:
        raise ToolInputError("This event does not repeat, so there is no future to split off. Use scope 'series'.")
    when = instant(rid, tz)
    before = _occurrences_before(master, rid) if rule is not None and "COUNT" in rule else None
    future_overrides = [o for o in overrides if instant(_rid(o), tz) >= when]
    for override in future_overrides:
        cal.subcomponents.remove(override)
    exdates = _exdates(master)
    future_exdates = [d for d in exdates if instant(d, tz) >= when]
    _set_exdates(master, [d for d in exdates if instant(d, tz) < when])
    future_rdates = [v for v in rdates if _starts_at(v, tz) >= when]
    _set_rdates(master, [v for v in rdates if _starts_at(v, tz) < when])
    # A rule that already ended before *rid* is left alone: a new UNTIL would make it run longer.
    if rule is not None and not (
        (before is not None and before >= int(rule["COUNT"][0]))
        or ("UNTIL" in rule and instant(rule["UNTIL"][0], tz) < when)
    ):
        new_rule = vRecur(dict(rule))
        new_rule.pop("COUNT", None)
        new_rule["UNTIL"] = [_until_before(master, rid, tz)]
        _set(master, "rrule", new_rule)
    return before, future_overrides, future_exdates, future_rdates


def split_future(cal: Calendar, rid: date | datetime, edits: Edits, tz: tzinfo, now: datetime) -> Calendar:
    """Truncate the series before *rid* and return a new resource holding the series from *rid* onwards."""
    master, _ = split(cal)
    template = copy.deepcopy(master)
    rule = rule_of(master)
    # An extra date is not produced by the rule, so a rule restarted there would shift every later occurrence.
    following = next(_rule_starts(master, rid, tz), None) if rule is not None else None
    if following is not None and instant(following, tz) != instant(rid, tz):
        raise ToolInputError(
            "That occurrence is an extra date between the dates of the repeat rule, so the series cannot be split "
            "there. Change it with scope='instance', or split at one of the rule's own dates."
        )
    total = int(rule["COUNT"][0]) if rule is not None and "COUNT" in rule else None
    before, future_overrides, future_exdates, future_rdates = truncate_before(cal, rid, tz)
    new_uid = f"{uuid.uuid4()}@{UID_DOMAIN}"
    length = _elapsed(master.start, master.end)
    fresh = Calendar()
    fresh.add("prodid", PRODID)
    fresh.add("version", ICAL_VERSION)
    head = copy.deepcopy(template)
    _set(head, "uid", new_uid)
    for name in ("dtstart", "dtend", "duration", "exdate", "rrule"):
        head.pop(name, None)
    head.add("dtstart", rid)
    head.add("dtend", shifted(rid, length, tz))
    if rule is not None and following is not None:
        new_rule = vRecur(dict(rule))
        if total is not None and before is not None:
            new_rule["COUNT"] = [max(1, total - before)]
        head.add("rrule", new_rule)
    for value in future_exdates:
        head.add("exdate", value)
    _set_rdates(head, [v for v in future_rdates if _starts_at(v, tz) != instant(rid, tz)])
    fresh.add_component(head)
    for override in future_overrides:
        moved = copy.deepcopy(override)
        _set(moved, "uid", new_uid)
        fresh.add_component(moved)
    _check_kind_change(head, future_overrides, edits)
    apply_edits(head, edits, tz, now)
    if edits.start is not None:
        shift = _wall_delta(rid, head.start)
        for moved in events_of(fresh):
            if moved is not head:
                _set(moved, "recurrence-id", _wall_shift(_rid(moved), shift))
        _set_exdates(head, [_wall_shift(d, shift) for d in _exdates(head)])
        _set_rdates(head, [_shift_rdate(v, shift) for v in _rdates(head)])
        if edits.rrule is None:
            _shift_until(head, shift)
    touch(master, now)
    return fresh
