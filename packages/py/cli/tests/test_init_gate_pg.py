"""The init gate against a live Postgres: the pods' wait passes only once init has opened it.

Runs under the same gate as the other contract suites -- ``RUN_PG_CONTRACT=1`` plus a reachable
``DATABASE_URL``; skipped otherwise.
"""

import asyncio
import os
from collections.abc import Iterator

import pytest
from cli import init_gate
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = pytest.mark.skipif(not os.getenv("RUN_PG_CONTRACT"), reason="RUN_PG_CONTRACT is not set")


async def _drop_gate(url: str) -> None:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP TABLE IF EXISTS init_gate"))
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def _fresh_database() -> Iterator[None]:
    # Read before a test can point the env elsewhere.
    url = init_gate.db_env.async_database_url
    asyncio.run(_drop_gate(url))
    yield
    asyncio.run(_drop_gate(url))


def _wait_once(revision: int) -> bool:
    """Whether the pods' wait passes for ``revision`` without having to poll again."""
    polls: list[float] = []

    async def stop(seconds: float) -> None:
        polls.append(seconds)
        raise TimeoutError

    try:
        asyncio.run(init_gate.wait_for_gate(revision, sleep=stop))
    except TimeoutError:
        return False
    return not polls


def test_the_gate_holds_until_init_opens_it_for_that_revision_or_a_later_one() -> None:
    # Before the first open the table does not even exist: a fresh database must read as closed.
    assert asyncio.run(init_gate.opened_revision()) is None
    assert not _wait_once(1)

    asyncio.run(init_gate.open_gate(1))
    assert _wait_once(1)
    assert not _wait_once(2)

    # Opening again (every deploy does) is idempotent, and never moves the gate back.
    asyncio.run(init_gate.open_gate(3))
    asyncio.run(init_gate.open_gate(2))
    assert asyncio.run(init_gate.opened_revision()) == 3
    assert _wait_once(2)


def test_an_unreachable_database_reads_as_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The pods start alongside an in-cluster Postgres that may not accept connections yet.
    monkeypatch.setattr(init_gate.db_env, "database_url", "postgresql://nobody:nothing@127.0.0.1:1/none")
    assert asyncio.run(init_gate.opened_revision()) is None
