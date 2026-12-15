"""The engine module's contract, without a database.

Importing ``db.engine`` must never connect, both probes must answer ``False`` rather than raise when
Postgres is unreachable, a connection that cannot open must be counted on its pool, and disposal
must leave the module ready to build fresh engines. The unreachable server is a closed local port, so
every probe fails fast and offline; the silent one a local socket that never answers; the refusing one
a local socket that answers the startup message as Postgres does when it refuses a connection.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from db import engine
from env.db import Env, _to_async_url

# Port 1 on loopback: nothing listens there, so a connection is refused immediately.
_UNREACHABLE = "postgresql://postgres:postgres@127.0.0.1:1/postgres"
_DB_ENV_KEYS = (
    "DATABASE_URL",
    *(f"POSTGRES_{part}" for part in ("HOST", "PORT", "USER", "PASSWORD", "DB", "SSL_MODE")),
)


@pytest.fixture
def unreachable(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(engine, "env", Env(database_url=_UNREACHABLE, _env_file=None))
    monkeypatch.setattr(engine, "_engine", None)
    monkeypatch.setattr(engine, "_session_maker", None)
    monkeypatch.setattr(engine, "_readiness_engine", None)
    yield


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("postgresql+asyncpg://u@h/d", "postgresql+asyncpg://u@h/d", id="already_async"),
        pytest.param("postgresql://u@h/d", "postgresql+asyncpg://u@h/d", id="postgresql"),
        pytest.param("postgres://u@h/d", "postgresql+asyncpg://u@h/d", id="postgres_alias"),
        pytest.param("sqlite:///x.db", "sqlite:///x.db", id="other_driver_untouched"),
    ],
)
def test_a_database_url_is_normalised_to_the_async_driver(url: str, expected: str) -> None:
    assert _to_async_url(url) == expected
    assert Env(database_url=url, _env_file=None).async_database_url == expected


@pytest.fixture
def no_db_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _DB_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.usefixtures("no_db_env")
@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        pytest.param(
            {"postgres_host": "db.example", "postgres_user": "app", "postgres_password": "pw", "postgres_db": "main"},
            "postgresql+asyncpg://app:pw@db.example:5432/main",
            id="parts",
        ),
        pytest.param(
            {"postgres_host": "db", "postgres_port": 6543, "postgres_ssl_mode": "require"},
            "postgresql+asyncpg://postgres:@db:6543/postgres?ssl=require",
            id="port_and_ssl",
        ),
        pytest.param(
            {"postgres_host": "db", "postgres_user": "a@b", "postgres_password": "p/w:@?"},
            "postgresql+asyncpg://a%40b:p%2Fw%3A%40%3F@db:5432/postgres",
            id="credentials_escaped",
        ),
        pytest.param(
            {"postgres_host": "2001:db8::1", "postgres_db": "tenant?archive"},
            "postgresql+asyncpg://postgres:@[2001:db8::1]:5432/tenant%3Farchive",
            id="ipv6_host_and_database_escaped",
        ),
    ],
)
def test_the_url_is_built_from_postgres_parts(settings: dict[str, object], expected: str) -> None:
    assert Env(_env_file=None, **settings).async_database_url == expected


@pytest.mark.usefixtures("no_db_env")
@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        pytest.param({}, "postgresql+asyncpg://postgres:postgres@localhost:5432/postgres", id="no_host"),
        pytest.param(
            {"postgres_host": "", "postgres_password": "pw"},
            "postgresql+asyncpg://postgres:postgres@localhost:5432/postgres",
            id="empty_host",
        ),
        pytest.param(
            {"database_url": "postgres://u@explicit/d", "postgres_host": "db"},
            "postgresql+asyncpg://u@explicit/d",
            id="explicit_url_wins",
        ),
    ],
)
def test_the_url_is_not_built_from_postgres_parts(settings: dict[str, object], expected: str) -> None:
    assert Env(_env_file=None, **settings).async_database_url == expected


@pytest.mark.usefixtures("no_db_env")
def test_postgres_parts_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "db.example")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")
    monkeypatch.setenv("POSTGRES_SSL_MODE", "require")

    expected = "postgresql+asyncpg://postgres:pw@db.example:5432/postgres?ssl=require"
    assert Env(_env_file=None).async_database_url == expected


@pytest.mark.usefixtures("unreachable")
async def test_probes_answer_false_when_postgres_is_unreachable() -> None:
    assert await engine.ping(timeout_s=5.0) is False
    assert await engine.readiness_ping(timeout_s=5.0) is False
    await engine.dispose_engine()


@pytest.mark.usefixtures("unreachable")
async def test_a_connection_that_cannot_open_counts_a_failed_attempt_on_its_pool(metric_reader: Any) -> None:
    # No statement is sent, so the database being down shows only as a failed connection attempt:
    # through the application pool for a request, through the readiness pool for kubelet's probe.
    assert await engine.ping(timeout_s=5.0) is False
    assert await engine.readiness_ping(timeout_s=5.0) is False
    await engine.dispose_engine()

    for pool in ("application", "readiness"):
        refused = {"db.client.connection.pool.name": pool, "error.type": "ConnectionRefusedError"}
        assert metric_reader.total("postgres.connection.attempts", refused) == 1
    assert metric_reader.total("postgres.connection.attempts") == 2
    assert metric_reader.total("db.client.operation.duration") == 0
    assert metric_reader.total("db.client.connection.timeouts") == 0
    assert metric_reader.total("db.client.connection.wait_time") == 0


@pytest.fixture
async def silent(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """A server that accepts connections and never answers, as Postgres behind a dropped route."""
    held: list[asyncio.StreamWriter] = []

    async def accept(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.append(writer)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    url = f"postgresql://postgres:postgres@127.0.0.1:{port}/postgres"
    monkeypatch.setattr(engine, "env", Env(database_url=url, _env_file=None))
    monkeypatch.setattr(engine, "_engine", None)
    monkeypatch.setattr(engine, "_session_maker", None)
    monkeypatch.setattr(engine, "_readiness_engine", None)
    yield
    await engine.dispose_engine()
    for writer in held:
        writer.close()
    server.close()
    await server.wait_closed()


@pytest.mark.usefixtures("silent")
async def test_a_probe_that_runs_out_of_time_counts_a_failed_attempt_on_the_readiness_pool(
    metric_reader: Any,
) -> None:
    # Nothing refuses the connection: the probe's own deadline cancels it, and that is the failure.
    assert await engine.readiness_ping(timeout_s=0.2) is False

    cancelled = {"db.client.connection.pool.name": "readiness", "error.type": "CancelledError"}
    assert metric_reader.total("postgres.connection.attempts", cancelled) == 1
    assert metric_reader.total("postgres.connection.attempts") == 1


@pytest.fixture
async def refusing(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """A server that answers every connection's startup as Postgres refusing it with SQLSTATE `request.param`."""
    sqlstate, message = request.param

    async def refuse(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            length = int.from_bytes(await reader.readexactly(4), "big")
            body = await reader.readexactly(length - 4)
            if body[:4] != (80877103).to_bytes(4, "big"):  # the startup message, not an SSLRequest
                break
            writer.write(b"N")  # no TLS
        fields = b"".join(code + value.encode() + b"\0" for code, value in
                          ((b"S", "FATAL"), (b"V", "FATAL"), (b"C", sqlstate), (b"M", message)))  # fmt: skip
        writer.write(b"E" + (len(fields) + 5).to_bytes(4, "big") + fields + b"\0")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(refuse, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    url = f"postgresql://postgres:postgres@127.0.0.1:{port}/postgres"
    monkeypatch.setattr(engine, "env", Env(database_url=url, _env_file=None))
    monkeypatch.setattr(engine, "_engine", None)
    monkeypatch.setattr(engine, "_session_maker", None)
    monkeypatch.setattr(engine, "_readiness_engine", None)
    yield sqlstate
    await engine.dispose_engine()
    server.close()
    await server.wait_closed()


@pytest.mark.parametrize(
    ("refusing", "ready"),
    [
        # Postgres answered, so it is up: every slot is taken (by this app's replicas under load, or a
        # role's or database's connection limit). Readiness must not take the replicas out for that.
        pytest.param(("53300", "sorry, too many clients already"), True, id="out_of_slots"),
        # Postgres is not up yet: readiness must keep the replicas out.
        pytest.param(("57P03", "the database system is starting up"), False, id="starting_up"),
    ],
    indirect=["refusing"],
)
async def test_readiness_counts_postgres_out_of_slots_as_reachable(
    refusing: str, ready: bool, metric_reader: Any
) -> None:
    assert await engine.readiness_ping(timeout_s=5.0) is ready
    # Either way the refused connection still shows on the readiness pool, with Postgres's SQLSTATE.
    refused = {"db.client.connection.pool.name": "readiness", "error.type": refusing}
    assert metric_reader.total("postgres.connection.attempts", refused) == 1
    # /api/health reports through the application pool: there a refusal is a failure either way.
    assert await engine.ping(timeout_s=5.0) is False
