"""Shared by both suites."""

import pytest

from caldav_mcp.config import AccountSettings, Settings


@pytest.fixture(autouse=True)
def _only_the_settings_a_test_gives(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own variables (TZ above all) and `.env` file out of the tests."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)
    for settings in (AccountSettings, Settings):
        monkeypatch.setitem(settings.model_config, "env_file", None)  # ty: ignore[invalid-argument-type]  # a TypedDict
