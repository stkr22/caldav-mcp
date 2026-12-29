"""What every tool shares: the app context, tool registration, the guard around every tool, and notes."""

from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import ParamSpec

from mcp.server.mcpserver.tools import Tool
from mcp.types import CallToolResult, ToolAnnotations

from caldav_mcp.audit import log_operation
from caldav_mcp.config import MAX_MAX_EVENTS, Settings
from caldav_mcp.engine import Fetched
from caldav_mcp.errors import ToolInputError, error_message
from caldav_mcp.events import LIST_INCLUDE_FIELDS
from caldav_mcp.results import error_result
from caldav_mcp.sanitize import quoted
from caldav_mcp.session import Session

P = ParamSpec("P")

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
CREATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True)
UPDATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)


@dataclass
class App:
    """Everything a tool needs, built once at startup."""

    config: Settings
    session: Session
    clock: Callable[[], datetime] = field(default=lambda: datetime.now().astimezone())

    def now(self) -> datetime:
        """Return the current time in the server zone."""
        return self.clock().astimezone(self.config.TZ)


class Registry:
    """Collects the tools for the MCP server and makes each refuse arguments it does not have.

    The SDK ignores unknown arguments. An agent that misspells ``scope`` or ``calendar`` would then get an
    answer to a question it did not ask, without a word about it.
    """

    def __init__(self) -> None:
        """Start empty."""
        self.tools: list[Tool] = []

    def tool(
        self, *, name: str, annotations: ToolAnnotations
    ) -> Callable[[Callable[P, CallToolResult]], Callable[P, CallToolResult]]:
        """Register the decorated function as the tool *name*."""

        def decorator(fn: Callable[P, CallToolResult]) -> Callable[P, CallToolResult]:
            tool = Tool.from_function(
                fn, name=name, description=inspect.getdoc(fn), annotations=annotations, structured_output=False
            )
            loose = tool.fn_metadata.arg_model
            tool.fn_metadata.arg_model = type(loose.__name__, (loose,), {}, extra="forbid")
            tool.parameters = {**tool.parameters, "additionalProperties": False}
            self.tools.append(tool)
            return fn

        return decorator


def guarded(name: str) -> Callable[[Callable[P, CallToolResult]], Callable[P, CallToolResult]]:
    """Turn any failure in a tool into an error result and write one audit line.

    Returned, not raised as the SDK's ``ToolError``: the SDK would log the message, which can quote calendar
    names and uids, and put its own prefix in front of it.
    """

    def decorator(fn: Callable[P, CallToolResult]) -> Callable[P, CallToolResult]:
        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> CallToolResult:
            started = time.monotonic()
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                message = error_message(exc, name)
                log_operation(name, "error", (time.monotonic() - started) * 1000, error=type(exc).__name__)
                return error_result(message)
            log_operation(name, "ok", (time.monotonic() - started) * 1000)
            return result

        return wrapper

    return decorator


def parse_limit(limit: int | None, default: int) -> int:
    """Validate a caller's ``limit``."""
    if limit is None:
        return default
    if not 1 <= limit <= MAX_MAX_EVENTS:
        raise ToolInputError(f"limit must be between 1 and {MAX_MAX_EVENTS}.")
    return limit


def parse_include(include: list[str] | None) -> frozenset[str]:
    """Validate ``include``; ``all`` selects every optional field."""
    if not include:
        return frozenset()
    chosen = {item.strip().lower() for item in include}
    if "all" in chosen:
        return frozenset(LIST_INCLUDE_FIELDS)
    unknown = chosen - set(LIST_INCLUDE_FIELDS)
    if unknown:
        raise ToolInputError(
            f"include: unknown {', '.join(quoted(u, 30) for u in sorted(unknown))}. "
            f"Use any of: {', '.join(LIST_INCLUDE_FIELDS)}, all. "
            "`rrule` and `etag` come from caldav_get_event_by_uid."
        )
    return frozenset(chosen)


def unreadable_note(fetched: Fetched) -> list[str]:
    """Say that events without a start were left out, if there were any."""
    if not fetched.unreadable:
        return []
    return [f"{fetched.unreadable} event(s) without a start time could not be read and are not shown."]


def fetch_notes(fetched: Fetched, *, total: int, returned: int, filtered: bool) -> list[str]:
    """Say what the answer cannot say for itself: truncation, hidden items, partial failure, empty-and-why."""
    notes: list[str] = []
    if returned < total:
        notes.append(
            f"`limit` kept {returned} of {total} matching events. "
            f"Narrow the range or raise `limit` (at most {MAX_MAX_EVENTS})."
        )
    if fetched.errors:
        names = ", ".join(repr(e["calendar"]) for e in fetched.errors)
        notes.append(f"INCOMPLETE: could not read calendar(s) {names}; events from them are missing. See `errors`.")
    if fetched.cancelled_hidden:
        notes.append(f"{fetched.cancelled_hidden} cancelled event(s) are not shown.")
    notes += unreadable_note(fetched)
    if filtered and fetched.plan.reasons:
        notes.append("Matching note: " + "; ".join(fetched.plan.reasons) + ".")
    if total == 0 and not fetched.errors:
        where = ", ".join(repr(c) for c in fetched.calendars)
        if filtered and not fetched.plan.terms:
            notes.append(
                f"Nothing matched: {fetched.considered} event(s) exist in this range in {where}, "
                "none satisfy the filter."
            )
        elif filtered:
            notes.append(
                f"Nothing matched: no event in this range in {where} contains the searched text on the server."
            )
        else:
            notes.append(f"No events in this range in {where}.")
    return notes
