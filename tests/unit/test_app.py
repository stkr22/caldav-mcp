"""The assembled server: which tools exist, and how it behaves over real HTTP."""

import asyncio
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from caldav_mcp.app import create_server, http_app
from caldav_mcp.catalogue import ALL_TOOLS, READ_TOOLS
from caldav_mcp.config import Config, load_config
from tests.helpers import text

KEY = "unit-test-key-0123456789"


def make_config(**extra: str) -> Config:
    env = {
        "CALDAV_URL": "https://dav.example.net/",
        "CALDAV_USERNAME": "u",
        "CALDAV_PASSWORD": "p",
        "CALDAV_MCP_API_KEY": KEY,
        **extra,
    }
    return load_config(env)


def registered(config: Config) -> set[str]:
    async def names() -> set[str]:
        async with Client(create_server(config)) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    return asyncio.run(names())


class TestRegistration:
    def test_default_registers_every_implemented_tool(self):
        assert registered(make_config()) == set(ALL_TOOLS)
        assert len(ALL_TOOLS) == 11

    def test_read_only_registers_no_write_tool(self):
        assert registered(make_config(CALDAV_MCP_READ_ONLY="1")) == set(READ_TOOLS)

    def test_allow_list_registers_exactly_that(self):
        assert registered(make_config(CALDAV_ALLOW_TOOLS="caldav_get_events,search_events")) == {
            "caldav_get_events",
            "caldav_search_events",
        }

    @pytest.mark.parametrize(
        "name", ["caldav_get_freebusy", "caldav_move_event", "caldav_add_attendee", "caldav_remove_attendee"]
    )
    def test_deny_list_removes_that_tool_alone(self, name):
        assert registered(make_config(CALDAV_DENY_TOOLS=name)) == set(ALL_TOOLS) - {name}

    def test_every_read_tool_is_marked_read_only_and_described(self):
        async def tools():
            async with Client(create_server(make_config())) as client:
                return (await client.list_tools()).tools

        for tool in asyncio.run(tools()):
            assert tool.annotations is not None
            if tool.name in READ_TOOLS:
                assert tool.annotations.read_only_hint is True
            assert len(tool.description or "") > 40, f"{tool.name} needs a real description"


class TestCalls:
    def call(self, tool: str, **args: object) -> tuple[bool, str]:
        async def run():
            async with Client(create_server(make_config())) as client:
                return await client.call_tool(tool, args)

        result = asyncio.run(run())
        return bool(result.is_error), text(result)

    def test_an_unknown_argument_is_refused_not_ignored(self):
        failed, answer = self.call("caldav_delete_event", uid="u", scoep="instance")
        assert failed and "scoep" in answer

    def test_every_tool_says_that_it_takes_no_other_arguments(self):
        async def tools():
            async with Client(create_server(make_config())) as client:
                return (await client.list_tools()).tools

        assert all(tool.input_schema["additionalProperties"] is False for tool in asyncio.run(tools()))

    def test_an_error_reaches_the_agent_as_written_and_stays_out_of_the_log(self, caplog):
        caplog.set_level(logging.INFO)  # what main() sets
        failed, answer = self.call("caldav_get_events", start="private words")
        assert failed and answer.startswith("Could not read 'private words'")
        assert "private words" not in caplog.text


@pytest.fixture
def live() -> Iterator[str]:
    """The real HTTP app with the real middleware, on a free port."""
    config = make_config()
    app = http_app(create_server(config), config)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def get(url: str, headers: dict[str, str] | None = None, data: bytes | None = None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers or {}, data=data)  # noqa: S310 - test URL on loopback
    try:
        with urllib.request.urlopen(req, timeout=10) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


class TestOverHttp:
    def test_health_answers_without_a_key(self, live):
        assert get(f"{live}/health") == (200, b"ok")

    def test_the_mcp_endpoint_refuses_everything_without_the_key(self, live):
        init = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
        headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
        assert get(f"{live}/mcp", headers, init)[0] == 401
        assert get(f"{live}/mcp", {**headers, "x-api-key": "wrong"}, init)[0] == 401

    def test_with_the_key_a_client_can_list_tools(self, live):
        async def tools() -> set[str]:
            http = httpx2.AsyncClient(headers={"authorization": f"Bearer {KEY}"})
            async with http, Client(streamable_http_client(f"{live}/mcp", http_client=http)) as client:
                return {t.name for t in (await client.list_tools()).tools}

        assert set(READ_TOOLS) <= asyncio.run(tools())

    def test_without_the_key_not_even_tools_list_is_visible(self, live, caplog):
        async def attempt() -> None:
            async with Client(f"{live}/mcp") as client:
                await client.list_tools()

        with pytest.raises(Exception):  # noqa: B017 - the client's error text is generic; the audit log is the proof
            asyncio.run(attempt())
        assert "no key" in caplog.text

    def test_a_kubernetes_style_host_header_is_not_rejected(self, live):
        # A service reaches the pod as e.g. caldav-mcp.default.svc.cluster.local, not localhost.
        init = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}'
        headers = {
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "x-api-key": KEY,
            "host": "caldav-mcp.default.svc.cluster.local:8080",
        }
        code, body = get(f"{live}/mcp", headers, init)
        assert code == 200 and b"caldav-mcp" in body
