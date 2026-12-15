"""The application engine's database client metrics, against a live Postgres.

The ways they could lie: the application engine not instrumented at all, a statement's kind or a
refusal not told apart, a leading comment or `WITH` clause hiding a statement's kind, a failed
statement not counted, a held connection not shown as used, a request that gave up on an exhausted
pool not counted, and a connection attempt that succeeded not counted on its pool. Only a server can
answer those.

Runs under the same gate as the other contract suites -- ``RUN_PG_CONTRACT=1`` plus a reachable
``DATABASE_URL`` (``bunx nx run db:test-pg-contract``); skipped otherwise.
"""

import os
from collections.abc import AsyncIterator
from typing import Any

import env.db
import pytest
from db import _metrics, engine
from sqlalchemy import column, exc, select, table, text
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = pytest.mark.skipif(not os.getenv("RUN_PG_CONTRACT"), reason="RUN_PG_CONTRACT is not set")


@pytest.fixture
async def fresh_engine(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setattr(engine, "_engine", None)
    monkeypatch.setattr(engine, "_session_maker", None)
    monkeypatch.setattr(engine, "_readiness_engine", None)
    try:
        yield
    finally:
        await engine.dispose_engine()


def _connections(metric_reader: Any, state: str) -> float:
    (point,) = metric_reader.points("db.client.connection.count", {"db.client.connection.state": state})
    return point.value


@pytest.mark.usefixtures("fresh_engine")
async def test_statements_record_their_kind_and_postgres_refusals(metric_reader: Any) -> None:
    async with engine.get_engine().connect() as connection:
        await connection.execute(text("CREATE TEMPORARY TABLE metrics_probe (id integer PRIMARY KEY)"))
        await connection.execute(text("INSERT INTO metrics_probe VALUES (1)"))
        await connection.execute(text("SELECT id FROM metrics_probe"))
        assert _connections(metric_reader, "used") == 1
        with pytest.raises(exc.IntegrityError):
            await connection.execute(text("INSERT INTO metrics_probe VALUES (1)"))

    assert _connections(metric_reader, "used") == 0
    assert _connections(metric_reader, "idle") == 1
    inserts = metric_reader.points("db.client.operation.duration", {"db.operation.name": "INSERT"})
    assert sorted(point.attributes.get("error.type", "") for point in inserts) == ["", "23505"]
    assert sorted(point.attributes.get("db.response.status_code", "") for point in inserts) == ["", "23505"]
    assert {point.attributes["db.system.name"] for point in inserts} == {"postgresql"}
    assert {point.attributes["db.namespace"] for point in inserts} == {engine.get_engine().url.database}
    assert metric_reader.total("db.client.operation.duration", {"db.operation.name": "SELECT"}) >= 1
    assert metric_reader.total("db.client.operation.duration", {"db.operation.name": "OTHER"}) >= 1
    assert metric_reader.total("db.client.connection.wait_time") >= 1


@pytest.mark.usefixtures("fresh_engine")
async def test_each_pool_counts_its_connection_attempts(metric_reader: Any) -> None:
    assert await engine.ping() is True
    assert await engine.readiness_ping() is True

    for pool in ("application", "readiness"):
        points = metric_reader.points("postgres.connection.attempts", {"db.client.connection.pool.name": pool})
        assert [(point.value, point.attributes.get("error.type")) for point in points] == [(1, None)]
    # The readiness engine's connections are not the application pool's: no wait recorded for them.
    assert metric_reader.total("db.client.connection.wait_time") == 1


@pytest.mark.usefixtures("fresh_engine")
async def test_a_statement_behind_a_cte_or_a_comment_records_its_own_kind(metric_reader: Any) -> None:
    probe = table("metrics_probe", column("id"))
    recent = select(probe.c.id).where(probe.c.id > 0).cte("recent")
    async with engine.get_engine().connect() as connection:
        await connection.execute(text("CREATE TEMPORARY TABLE metrics_probe (id integer PRIMARY KEY)"))
        await connection.execute(
            text("/* seed (select) */ WITH RECURSIVE n(i) AS (SELECT 1) INSERT INTO metrics_probe SELECT i FROM n")
        )
        await connection.execute(text("-- the newest\nWITH r AS (SELECT id FROM metrics_probe) SELECT id FROM r"))
        await connection.execute(select(recent.c.id))

    assert metric_reader.total("db.client.operation.duration", {"db.operation.name": "INSERT"}) == 1
    assert metric_reader.total("db.client.operation.duration", {"db.operation.name": "SELECT"}) == 2
    assert metric_reader.total("db.client.operation.duration", {"db.operation.name": "OTHER"}) == 1


async def test_a_request_that_finds_the_pool_exhausted_counts_a_timeout(metric_reader: Any) -> None:
    exhausted = create_async_engine(
        env.db.env.async_database_url,
        poolclass=_metrics.InstrumentedPool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.1,
    )
    try:
        async with exhausted.connect():
            with pytest.raises(exc.TimeoutError):
                async with exhausted.connect():
                    pass
    finally:
        await exhausted.dispose()

    assert metric_reader.total("db.client.connection.timeouts") == 1
    assert metric_reader.total("db.client.connection.wait_time") == 1
    # The request that timed out never tried to open a connection.
    assert metric_reader.total("postgres.connection.attempts") == 1
