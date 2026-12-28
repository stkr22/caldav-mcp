"""The test server checks passwords; if it accepted any, the suite could not notice a login problem."""

from __future__ import annotations

import niquests
import pytest
from caldav.davclient import DAVClient

from tests.integration.conftest import BASE, PASSWORD, USER


@pytest.mark.parametrize(("password", "status"), [(PASSWORD, 207), (f"{PASSWORD}-wrong", 401)])
def test_server_checks_the_password(dav: DAVClient, password: str, status: int) -> None:
    answer = niquests.request("PROPFIND", f"{BASE}/{USER}/", auth=(USER, password), headers={"Depth": "0"}, timeout=15)
    assert answer.status_code == status
