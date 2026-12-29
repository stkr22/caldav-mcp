"""Settings, read once at startup from the environment (or a ``.env`` file for local use).

A field is named after its variable, so pydantic's own errors tell the operator which one to fix. Two rules:

* A variable that is set but empty is an error, never "use the default": whoever wrote ``CALDAV_ALLOW_TOOLS=`` meant
  to restrict something, and opening everything is the one wrong answer. So ``env_ignore_empty`` stays off.
* A switch that lifts a protection takes only the exact words ``true`` and ``false`` (:data:`ExactSwitch`).
"""

from __future__ import annotations

import ipaddress
import os
from functools import cached_property
from typing import Annotated, Literal, Self, get_args
from zoneinfo import ZoneInfo

from pydantic import BeforeValidator, Field, FilePath, HttpUrl, Secret, StringConstraints, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from caldav_mcp.toolfilter import ToolFilter, build_tool_filter

MAX_MAX_EVENTS = 500
HEALTH_PATH = "/health"

#: Removed from the process environment once read, so that no child process inherits them.
_SCRUBBED = ("CALDAV_USERNAME", "CALDAV_PASSWORD", "CALDAV_MCP_API_KEY")

type ExactSwitch = Literal["true", "false"]
#: A key mounted from a file often ends in a newline, which no HTTP header can carry.
type ApiKey = Secret[Annotated[str, StringConstraints(strip_whitespace=True, min_length=16)]]
type NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class AccountSettings(BaseSettings):
    """The CalDAV account: all that a tool which never listens (the probe) needs."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True, hide_input_in_errors=True)

    CALDAV_URL: HttpUrl
    CALDAV_USERNAME: Annotated[str, Field(min_length=1, repr=False)]
    CALDAV_PASSWORD: Secret[Annotated[str, Field(min_length=1)]]
    CALDAV_ALLOW_PLAINTEXT: ExactSwitch = "false"
    CALDAV_MCP_CALDAV_VERIFY_SSL: bool = True
    CALDAV_TIMEOUT_SECONDS: int = Field(default=20, ge=1, le=300)

    @classmethod
    def load(cls) -> Self:
        """Read the settings, then drop the credentials from the environment, even if the settings are refused."""
        try:
            return cls()
        finally:
            for name in _SCRUBBED:
                os.environ.pop(name, None)

    @model_validator(mode="after")
    def _check_url(self) -> Self:
        url = self.CALDAV_URL
        if url.username or url.password:
            raise ValueError("CALDAV_URL must not contain credentials: use CALDAV_USERNAME and CALDAV_PASSWORD")
        if url.query is not None or url.fragment is not None:
            raise ValueError("CALDAV_URL must not carry a query string or a fragment")
        if url.scheme == "http" and not _is_loopback(url.host or "") and self.CALDAV_ALLOW_PLAINTEXT == "false":
            raise ValueError(
                "CALDAV_URL uses plain http to a non-local host, so the password and every event would be sent "
                "unencrypted. Use https://, or set CALDAV_ALLOW_PLAINTEXT=true if this network is trusted end to end"
            )
        return self


class Settings(AccountSettings):
    """Everything the MCP server needs."""

    CALDAV_MCP_API_KEY: ApiKey | None = None
    CALDAV_MCP_ALLOW_NO_AUTH: ExactSwitch = "false"

    CALDAV_ALLOW_TOOLS: NonEmptyText | None = None
    CALDAV_DENY_TOOLS: NonEmptyText | None = None
    CALDAV_MCP_READ_ONLY: bool = False

    TZ: ZoneInfo = ZoneInfo("UTC")
    CALDAV_WEEK_START: Annotated[Weekday, BeforeValidator(str.lower)] = "monday"
    CALDAV_DEFAULT_CALENDAR: NonEmptyText | None = None
    CALDAV_MAX_EVENTS: int = Field(default=50, ge=1, le=MAX_MAX_EVENTS)

    CALDAV_MCP_PORT: int = Field(default=8080, ge=1, le=65535)
    CALDAV_MCP_PATH: str = Field(default="/mcp", pattern="^/")
    CALDAV_MCP_TLS_CERT: FilePath | None = None
    CALDAV_MCP_TLS_KEY: FilePath | None = None
    CALDAV_MCP_TLS_CA_BUNDLE: FilePath | None = None
    CALDAV_MCP_TRUST_PROXY: ExactSwitch = "false"
    CALDAV_MCP_RATE_LIMIT_MAX_FAILURES: int = Field(default=10, ge=1, le=1000)
    CALDAV_MCP_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, ge=1, le=86400)

    @property
    def first_weekday(self) -> int:
        """The first day of the week as ``date.weekday()`` counts: Monday is 0."""
        return get_args(Weekday).index(self.CALDAV_WEEK_START)

    @cached_property
    def tool_filter(self) -> ToolFilter:
        """Which tools to register."""
        return build_tool_filter(self.CALDAV_ALLOW_TOOLS, self.CALDAV_DENY_TOOLS, read_only=self.CALDAV_MCP_READ_ONLY)

    @model_validator(mode="after")
    def _check_server(self) -> Self:
        if self.CALDAV_MCP_API_KEY is None and self.CALDAV_MCP_ALLOW_NO_AUTH == "false":
            raise ValueError(
                "CALDAV_MCP_API_KEY is not set, so the endpoint would accept anyone. Set a key of at least 16 "
                "characters, or set CALDAV_MCP_ALLOW_NO_AUTH=true to run without one"
            )
        if self.CALDAV_MCP_PATH.rstrip("/") == HEALTH_PATH:
            raise ValueError(f"CALDAV_MCP_PATH must not be {HEALTH_PATH}, which is the unauthenticated probe route")
        if (self.CALDAV_MCP_TLS_CERT is None) != (self.CALDAV_MCP_TLS_KEY is None):
            raise ValueError("CALDAV_MCP_TLS_CERT and CALDAV_MCP_TLS_KEY must be set together")
        if self.CALDAV_MCP_TLS_CA_BUNDLE and not self.CALDAV_MCP_TLS_CERT:
            raise ValueError(
                "CALDAV_MCP_TLS_CA_BUNDLE asks for client certificates, which needs built-in TLS: set "
                "CALDAV_MCP_TLS_CERT and CALDAV_MCP_TLS_KEY too"
            )
        _ = self.tool_filter  # refuse an unknown tool name here, with everything else
        return self
