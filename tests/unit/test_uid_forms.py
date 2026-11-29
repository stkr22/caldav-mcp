"""The uid is accepted with or without this server's suffix."""

import pytest

from caldav_mcp.engine import uid_forms


@pytest.mark.parametrize(
    ("given", "tried"),
    [
        ("3ce41e34-2eab", ["3ce41e34-2eab", "3ce41e34-2eab@caldav-mcp"]),
        ("3ce41e34-2eab@caldav-mcp", ["3ce41e34-2eab@caldav-mcp", "3ce41e34-2eab"]),
        ("abc@other.example", ["abc@other.example"]),
        ("@caldav-mcp", ["@caldav-mcp"]),
    ],
)
def test_uid_forms(given, tried):
    assert uid_forms(given) == tried
