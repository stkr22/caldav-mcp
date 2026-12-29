"""Small helpers for reading tool results with honest types."""

from typing import Any

from mcp.types import CallToolResult, TextContent

from caldav_mcp.config import Settings

API_KEY = "unit-test-key-0123456789"


def text(result: CallToolResult, index: int = 0) -> str:
    """Return the text of one content block, failing if it is not text."""
    block = result.content[index]
    assert isinstance(block, TextContent), type(block)
    return block.text


def structured(result: CallToolResult) -> dict[str, Any]:
    """Return the structured content, failing if there is none."""
    assert result.structured_content is not None
    return result.structured_content


def make_settings(**changes: Any) -> Settings:
    """Return valid settings for a server nobody connects to, with *changes*."""
    values = {
        "CALDAV_URL": "https://dav.example.net/",
        "CALDAV_USERNAME": "u",
        "CALDAV_PASSWORD": "p",
        "CALDAV_MCP_API_KEY": API_KEY,
    }
    return Settings.model_validate(values | changes)
