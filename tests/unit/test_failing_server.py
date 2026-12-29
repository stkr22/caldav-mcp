"""What the agent is told when the CalDAV server misbehaves, over a real connection to a stub server."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from mcp import Client

from caldav_mcp.app import create_server
from caldav_mcp.config import load_config
from tests.helpers import text

PASSWORD = "stub-password-hunter2"
LOGIN_PAGE = b"<html><body>Please log in</body></html>"
#: A principal that is its own calendar home, with one calendar.
ONE_CALENDAR = b"""<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
<response><href>/</href><propstat><prop>
  <current-user-principal><href>/</href></current-user-principal>
  <C:calendar-home-set><href>/</href></C:calendar-home-set>
</prop><status>HTTP/1.1 200 OK</status></propstat></response>
<response><href>/work/</href><propstat><prop>
  <displayname>Work</displayname><resourcetype><collection/><C:calendar/></resourcetype>
  <C:supported-calendar-component-set><C:comp name="VEVENT"/></C:supported-calendar-component-set>
</prop><status>HTTP/1.1 200 OK</status></propstat></response>
</multistatus>"""


@dataclass
class Answer:
    status: int
    body: bytes = b""
    content_type: str = "application/xml"
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0
    hang_up: bool = False


CALENDARS = Answer(207, ONE_CALENDAR)


@pytest.fixture
def stub() -> Iterator[Callable[..., int]]:
    """Start a server that gives one answer to everything, or one per method; return its port."""
    running: list[ThreadingHTTPServer] = []

    def start(answer: Answer, **per_method: Answer) -> int:
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def reply(self) -> None:
                self.rfile.read(int(self.headers.get("content-length") or 0))
                chosen = per_method.get(self.command, answer)
                time.sleep(chosen.delay)
                if chosen.hang_up:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                    return
                self.send_response(chosen.status)
                for name, value in {"Content-Type": chosen.content_type, **chosen.headers}.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(chosen.body)))
                self.end_headers()
                self.wfile.write(chosen.body)

            do_GET = do_PROPFIND = do_REPORT = reply  # noqa: N815 - names http.server looks for

            def log_message(self, format: str, *args: object) -> None:
                pass

        class Quiet(ThreadingHTTPServer):
            def handle_error(self, request: object, client_address: object) -> None:
                """A client that gave up waiting is part of the test, not worth a traceback."""

        server = Quiet(("127.0.0.1", 0), Handler)
        running.append(server)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return server.server_address[1]

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


def ask(port: int, tool: str = "caldav_get_events", **args: object) -> tuple[bool, str]:
    config = load_config(
        {
            "CALDAV_URL": f"http://127.0.0.1:{port}/",
            "CALDAV_USERNAME": "stub-user",
            "CALDAV_PASSWORD": PASSWORD,
            "CALDAV_MCP_API_KEY": "unit-test-key-0123456789",
            "CALDAV_TIMEOUT_SECONDS": "1",
        }
    )

    async def run():
        async with Client(create_server(config)) as client:
            return await client.call_tool(tool, args)

    result = asyncio.run(run())
    return bool(result.is_error), text(result, -1)


@pytest.mark.parametrize(
    ("status", "advice"),
    [
        (401, "CALDAV_PASSWORD"),
        (403, "permission"),
        (404, "Not found"),
        (429, "rate limiting"),
        (500, "HTTP 500"),
        (503, "HTTP 503"),
    ],
)
def test_a_refusal_names_the_status_and_nothing_secret(stub, status, advice):
    failed, message = ask(stub(Answer(status, b"trace: /srv/secret", "text/plain")))
    assert failed and advice in message
    for private in (PASSWORD, "stub-user", "127.0.0.1", "/srv/secret"):
        assert private not in message


@pytest.mark.parametrize(
    "answer",
    [
        Answer(200, LOGIN_PAGE, "text/html"),
        Answer(207, b"<html><p>gateway</html>", "text/html"),
        Answer(207, b'<?xml version="1.0"?><multistatus xmlns="DAV:"><resp'),
        Answer(302, headers={"Location": "https://login.example.com/"}),
        Answer(200),
    ],
    ids=["login page", "broken html", "cut-off xml", "redirect", "empty"],
)
@pytest.mark.parametrize("tool", ["caldav_list_calendars", "caldav_get_events", "caldav_get_freebusy"])
def test_an_answer_that_is_not_caldav_is_an_error_never_an_empty_calendar(stub, tool, answer):
    failed, message = ask(stub(answer), tool)
    assert failed and "not CalDAV" in message and "CALDAV_URL" in message


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("caldav_get_events", {}),
        ("caldav_search_events", {"query": "dentist"}),
        ("caldav_get_freebusy", {}),
        ("caldav_get_event_by_uid", {"uid": "u"}),
    ],
)
def test_a_login_page_after_the_calendars_were_listed_is_an_error_too(stub, tool, args):
    failed, message = ask(stub(CALENDARS, REPORT=Answer(200, LOGIN_PAGE, "text/html")), tool, **args)
    assert failed and "not CalDAV" in message


def test_the_stub_is_a_calendar_server_when_it_answers_properly(stub):
    """Without this, the tests above could pass because the stub never worked."""
    port = stub(CALENDARS, REPORT=Answer(207, b'<multistatus xmlns="DAV:"/>'))
    failed, listed = ask(port, "caldav_list_calendars")
    assert not failed and json.loads(listed)["calendars"] == [{"id": "work", "name": "Work"}]
    failed, events = ask(port)
    assert not failed and json.loads(events)["total"] == 0


def test_a_server_that_does_not_answer_in_time(stub):
    failed, message = ask(stub(Answer(207, delay=1.5)))
    assert failed and "did not answer in time" in message


def test_a_server_that_hangs_up(stub):
    failed, message = ask(stub(Answer(207, hang_up=True)))
    assert failed and "Could not reach" in message


def test_nothing_listening():
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    failed, message = ask(port)
    assert failed and "Could not reach" in message
