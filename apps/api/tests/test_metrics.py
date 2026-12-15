import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from api.routers.api.internal.health import PROBE_PATHS
from fastapi.testclient import TestClient

from conftest import build_app


def test_requests_are_recorded_through_the_process_meter_provider(metric_reader) -> None:
    with TestClient(build_app()) as client:
        assert client.get("/api/health").status_code == 200

    assert metric_reader.total("http.server.request.duration", {"http.route": "/api/health"}) == 1


def test_probes_are_left_out_of_the_server_metrics(metric_reader) -> None:
    with TestClient(build_app()) as client:
        for probe in PROBE_PATHS:
            assert client.get(probe).status_code != 404

    assert metric_reader.total("http.server.request.duration") == 0


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def local_url() -> Iterator[str]:
    """A real HTTP server on loopback: the instrumentor wraps httpx's network transport, not a mock one."""
    server = HTTPServer(("127.0.0.1", 0), _Ok)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


def test_outbound_calls_record_the_stable_http_client_metric(metric_reader, local_url: str) -> None:
    build_app()  # instruments httpx
    assert httpx.get(local_url).status_code == 204

    assert metric_reader.total("http.client.request.duration", {"http.request.method": "GET"}) == 1
    assert metric_reader.total("http.client.duration") == 0  # the old semconv's ms histogram


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        (None, "http"),
        ("", "http"),
        ("database", "database,http"),
        ("database, gen_ai_latest_experimental", "database,gen_ai_latest_experimental,http"),
        ("http", "http"),
        ("database,http/dup", "database,http/dup"),
    ],
)
def test_the_http_opt_in_joins_the_domains_already_listed(
    monkeypatch: pytest.MonkeyPatch, configured: str | None, expected: str
) -> None:
    """An opt-in set for another domain keeps it and gains `http`; an HTTP mode already chosen stays."""
    from api.main import SEMCONV_OPT_IN, opt_in_to_stable_http_semconv  # after conftest disables telemetry

    if configured is None:
        monkeypatch.delenv(SEMCONV_OPT_IN, raising=False)
    else:
        monkeypatch.setenv(SEMCONV_OPT_IN, configured)

    opt_in_to_stable_http_semconv()

    assert os.environ[SEMCONV_OPT_IN] == expected
