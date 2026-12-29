"""The rules we add to the settings: what refuses to start, and what is never shown.

Not here: that pydantic reads integers, booleans, paths and bounds. The declarations say that.
"""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from caldav_mcp.config import AccountSettings, Settings

KEY = "k" * 20
VALID = {
    "CALDAV_URL": "https://dav.example.net/",
    "CALDAV_USERNAME": "me",
    "CALDAV_PASSWORD": "secret-pw",
    "CALDAV_MCP_API_KEY": KEY,
}


@pytest.fixture
def load(monkeypatch):
    """Load the settings from a valid environment with changes; None removes a variable."""

    def load(cls: type[AccountSettings] = Settings, **changes: str | None) -> Any:
        for name, value in {**VALID, **changes}.items():
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
        return cls()

    return load


@pytest.fixture
def refused(load):
    def refused(**changes: str | None) -> str:
        with pytest.raises(ValidationError) as info:
            load(**changes)
        return str(info.value)

    return refused


def test_the_safe_choice_is_the_default(load):
    settings = load()
    assert settings.CALDAV_MCP_CALDAV_VERIFY_SSL is True
    assert settings.CALDAV_ALLOW_PLAINTEXT == settings.CALDAV_MCP_TRUST_PROXY == "false"
    assert settings.TZ.key == "UTC" and settings.first_weekday == 0


class TestSecrets:
    def test_neither_the_settings_nor_an_error_show_them(self, load, refused):
        shown = repr(load(CALDAV_USERNAME="private-user"))
        assert not [s for s in ("secret-pw", KEY, "private-user") if s in shown]
        assert "hunter2" not in refused(CALDAV_URL="https://admin:hunter2@host:99999")
        assert "hunter2" not in refused(CALDAV_URL="https://admin:hunter2@dav.example.net/")
        assert "hunter2" not in refused(CALDAV_MCP_API_KEY="hunter2")


class TestInboundAuth:
    def test_no_key_refuses_to_start_and_names_the_way_out(self, refused):
        assert "CALDAV_MCP_ALLOW_NO_AUTH" in refused(CALDAV_MCP_API_KEY=None)

    def test_the_explicit_opt_out_starts_without_a_key(self, load):
        assert load(CALDAV_MCP_API_KEY=None, CALDAV_MCP_ALLOW_NO_AUTH="true").CALDAV_MCP_API_KEY is None

    def test_a_short_key_is_refused_also_when_only_spaces_make_it_long(self, refused):
        assert "CALDAV_MCP_API_KEY" in refused(CALDAV_MCP_API_KEY="short" + " " * 20)

    def test_the_newline_at_the_end_of_a_mounted_key_is_not_part_of_it(self, load):
        assert load(CALDAV_MCP_API_KEY=KEY + "\n").CALDAV_MCP_API_KEY.get_secret_value() == KEY

    def test_a_tool_that_never_listens_needs_no_key(self, load):
        assert load(AccountSettings, CALDAV_MCP_API_KEY=None).CALDAV_USERNAME == "me"


@pytest.mark.parametrize("switch", ["CALDAV_MCP_ALLOW_NO_AUTH", "CALDAV_ALLOW_PLAINTEXT", "CALDAV_MCP_TRUST_PROXY"])
@pytest.mark.parametrize("value", ["1", "yes", "TRUE"])
def test_a_switch_that_lifts_a_protection_takes_only_the_exact_word(refused, switch, value):
    assert switch in refused(**{switch: value})


@pytest.mark.parametrize("switch", ["CALDAV_MCP_CALDAV_VERIFY_SSL", "CALDAV_MCP_READ_ONLY"])
def test_a_typo_in_a_protecting_switch_stops_the_server(refused, switch):
    assert switch in refused(**{switch: "ture"})


class TestUrl:
    @pytest.mark.parametrize("url", ["https://u:p@dav.example.net/", "https://me@dav.example.net/"])
    def test_credentials_do_not_belong_in_it(self, refused, url):
        assert "must not contain credentials" in refused(CALDAV_URL=url)

    @pytest.mark.parametrize("url", ["https://dav.example.net/?x=1", "https://dav.example.net/#x"])
    def test_a_query_or_fragment_is_refused(self, refused, url):
        assert "query string" in refused(CALDAV_URL=url)

    def test_plain_http_to_a_remote_host_needs_the_opt_in(self, load, refused):
        assert "plain http" in refused(CALDAV_URL="http://dav.example.net/")
        assert load(CALDAV_URL="http://dav.example.net/", CALDAV_ALLOW_PLAINTEXT="true")

    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "radicale.localhost", "[::1]"])
    def test_plain_http_to_this_machine_is_fine(self, load, host):
        assert load(CALDAV_URL=f"http://{host}:5232/")

    @pytest.mark.parametrize("host", ["localhost.example.net", "192.168.1.2"])
    def test_a_host_that_only_looks_local_is_remote(self, refused, host):
        assert "plain http" in refused(CALDAV_URL=f"http://{host}/")


def test_an_empty_variable_counts_as_not_set(load, refused):
    optional = [name for name in Settings.model_fields if name not in VALID and not name.endswith("_TOOLS")]
    assert load(**dict.fromkeys(optional, "")) == load(**dict.fromkeys(optional))
    assert "CALDAV_MCP_ALLOW_NO_AUTH" in refused(CALDAV_MCP_API_KEY="")
    assert "CALDAV_PASSWORD" in refused(CALDAV_PASSWORD="")


class TestTools:
    @pytest.mark.parametrize("name", ["CALDAV_ALLOW_TOOLS", "CALDAV_DENY_TOOLS"])
    @pytest.mark.parametrize("value", ["", "  "])
    def test_a_list_that_is_set_but_empty_never_means_every_tool(self, refused, name, value):
        assert name in refused(**{name: value})

    def test_an_unknown_name_is_reported_with_the_other_settings(self, refused):
        assert "CALDAV_DENY_TOOLS: unknown tool" in refused(CALDAV_DENY_TOOLS="caldav_delet_event")


def test_the_week_can_start_on_any_day_in_any_case(load):
    assert load(CALDAV_WEEK_START="Sunday").first_weekday == 6


@pytest.mark.parametrize("path", ["/health", "/health/", "mcp"])
def test_the_path_is_absolute_and_not_the_open_probe_route(refused, path):
    assert "CALDAV_MCP_PATH" in refused(CALDAV_MCP_PATH=path)


class TestTlsFiles:
    @pytest.fixture
    def pem(self, tmp_path: Path) -> str:
        (tmp_path / "x.pem").touch()
        return str(tmp_path / "x.pem")

    @pytest.mark.parametrize("alone", ["CALDAV_MCP_TLS_CERT", "CALDAV_MCP_TLS_KEY"])
    def test_certificate_and_key_come_together(self, refused, pem, alone):
        assert "together" in refused(**{alone: pem})

    def test_a_client_ca_without_tls_is_refused_not_ignored(self, refused, pem):
        assert "needs built-in TLS" in refused(CALDAV_MCP_TLS_CA_BUNDLE=pem)
