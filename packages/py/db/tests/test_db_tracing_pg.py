"""The application engine's statement spans, against a live Postgres.

The ways they could lie: a statement's span not nested in the request that ran it (SQLAlchemy runs
its events in a greenlet of its own), two concurrent requests' statements crossed, a refusal not
marked, a refused value or a statement carried on the span, and a statement outside any traced work
starting a trace of its own.

Runs under the same gate as the other contract suites -- ``RUN_PG_CONTRACT=1`` plus a reachable
``DATABASE_URL`` (``bunx nx run db:test-pg-contract``); skipped otherwise.
"""

import asyncio
import os
from collections.abc import AsyncIterator

import pytest
from db import _tracing, engine
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import exc, text

pytestmark = pytest.mark.skipif(not os.getenv("RUN_PG_CONTRACT"), reason="RUN_PG_CONTRACT is not set")


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
async def tracer(monkeypatch: pytest.MonkeyPatch, spans: InMemorySpanExporter) -> AsyncIterator[trace.Tracer]:
    """An in-memory provider's tracer, for the statements and the test's own spans; the global provider is untouched."""
    monkeypatch.setattr(engine, "_engine", None)
    monkeypatch.setattr(engine, "_session_maker", None)
    monkeypatch.setattr(engine, "_readiness_engine", None)
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    monkeypatch.setattr(_tracing, "_tracer", provider.get_tracer("test"))
    try:
        yield provider.get_tracer("test")
    finally:
        await engine.dispose_engine()


def _statements(spans: InMemorySpanExporter) -> list[ReadableSpan]:
    return [span for span in spans.get_finished_spans() if span.kind is trace.SpanKind.CLIENT]


async def test_statements_are_spans_in_the_request_that_ran_them(
    tracer: trace.Tracer, spans: InMemorySpanExporter
) -> None:
    async with engine.get_engine().connect() as connection:
        with tracer.start_as_current_span("POST /api/items") as request:
            await connection.execute(text("CREATE TEMPORARY TABLE tracing_probe (id integer PRIMARY KEY)"))
            await connection.execute(text("INSERT INTO tracing_probe VALUES (4242)"))
            with pytest.raises(exc.IntegrityError):
                await connection.execute(text("INSERT INTO tracing_probe VALUES (4242)"))

    database = engine.get_engine().url.database
    statements = _statements(spans)
    assert [span.name for span in statements] == [f"OTHER {database}", f"INSERT {database}", f"INSERT {database}"]
    for span in statements:
        assert span.parent is not None and span.parent.span_id == request.get_span_context().span_id
        assert span.context.trace_id == request.get_span_context().trace_id
        assert span.attributes["db.system.name"] == "postgresql"
        assert span.attributes["db.namespace"] == database
    _, inserted, refused = statements
    assert inserted.status.status_code is trace.StatusCode.UNSET
    assert "error.type" not in inserted.attributes
    assert refused.status.status_code is trace.StatusCode.ERROR
    assert refused.status.description is None
    assert refused.attributes["error.type"] == refused.attributes["db.response.status_code"] == "23505"
    assert not refused.events, "an exception event carries Postgres's message, which quotes the refused value"
    assert all("4242" not in str(value) for span in statements for value in span.attributes.values())


async def test_concurrent_requests_keep_their_own_statements(tracer: trace.Tracer, spans: InMemorySpanExporter) -> None:
    async def request(name: str) -> trace.SpanContext:
        with tracer.start_as_current_span(name) as span:
            async with engine.get_session_maker()() as session:
                for _ in range(3):
                    await session.execute(text("SELECT pg_sleep(0.01)"))
            return span.get_span_context()

    first, second = await asyncio.gather(request("first"), request("second"))

    parents = [span.parent.span_id for span in _statements(spans) if span.parent is not None]
    assert sorted(parents) == sorted([first.span_id] * 3 + [second.span_id] * 3)


@pytest.mark.usefixtures("tracer")
async def test_a_statement_outside_traced_work_has_no_span(spans: InMemorySpanExporter) -> None:
    assert await engine.ping()

    assert spans.get_finished_spans() == ()
