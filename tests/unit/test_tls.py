"""Built-in TLS, with real handshakes: `CALDAV_MCP_TLS_CA_BUNDLE` must turn away callers without a certificate."""

from __future__ import annotations

import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import trustme
import uvicorn

from caldav_mcp.app import create_server, http_app, tls_options
from caldav_mcp.config import load_config


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    return trustme.CA()


@pytest.fixture
def serve(ca: trustme.CA, tmp_path: Path) -> Iterator[Callable[..., str]]:
    """Serve the app over TLS, as main() would; return its URL."""
    stops = []

    def start(**extra: str) -> str:
        own = ca.issue_cert("127.0.0.1")
        cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
        own.cert_chain_pems[0].write_to_path(cert)
        own.private_key_pem.write_to_path(key)
        config = load_config(
            {
                "CALDAV_URL": "https://dav.example.net/",
                "CALDAV_USERNAME": "u",
                "CALDAV_PASSWORD": "p",
                "CALDAV_MCP_API_KEY": "unit-test-key-0123456789",
                "CALDAV_MCP_TLS_CERT": str(cert),
                "CALDAV_MCP_TLS_KEY": str(key),
                **extra,
            }
        )
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        app = http_app(create_server(config), config)
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", **tls_options(config))
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        stops.append((server, thread))
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        return f"https://127.0.0.1:{port}/health"

    yield start
    for server, thread in stops:
        server.should_exit = True
        thread.join(timeout=5)


def health(url: str, ca: trustme.CA, client: trustme.LeafCert | None = None) -> bytes:
    context = ssl.create_default_context()
    ca.configure_trust(context)
    if client:
        client.configure_cert(context)
    with urllib.request.urlopen(url, timeout=5, context=context) as response:  # noqa: S310 - test URL on loopback
        return response.read()


def test_certificate_and_key_are_enough_for_tls(serve, ca):
    assert health(serve(), ca) == b"ok"


def test_with_a_ca_bundle_only_callers_with_its_certificate_get_in(serve, ca, tmp_path):
    clients = trustme.CA()
    bundle = tmp_path / "clients.pem"
    clients.cert_pem.write_to_path(bundle)
    url = serve(CALDAV_MCP_TLS_CA_BUNDLE=str(bundle))
    assert health(url, ca, clients.issue_cert("agent@example.com")) == b"ok"
    for stranger in (None, trustme.CA().issue_cert("agent@example.com")):
        with pytest.raises((urllib.error.URLError, OSError)):
            health(url, ca, stranger)
