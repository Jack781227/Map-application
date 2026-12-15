"""Hold the app's pods until the deployment's init steps have prepared the database.

`init-gate-open` records that the steps every pod reads from (the schema and its seeds) are done;
the Helm chart runs it as an init Job after them. `init-gate-wait` blocks until that record exists;
the chart runs it as an init container of each pod that reads the database, so a first `helm
install`, which applies the pods before its post-install init Jobs, cannot serve against an
unmigrated schema, and a step that runs out of retries leaves them waiting rather than serving.

The record is one row in a table this command owns and creates on first use, outside the models:
Alembic's autogenerate ignores a table no model describes (db.schema_filter), and the gate must be
readable before the first migration. `--revision` names the deploy the record is for (the Helm
release revision); `wait` passes once a deploy at that revision or later has opened the gate. Not an
init step (no `INIT_STEP`): Compose and Mistral Apps order their steps themselves. The commands are
`cli.commands.init_gate_open` and `cli.commands.init_gate_wait`, one per module.
"""

import asyncio
from collections.abc import Awaitable, Callable

import structlog
from env.db import env as db_env
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

logger = structlog.get_logger("init.gate")

_CREATE = text(
    "CREATE TABLE IF NOT EXISTS init_gate ("
    " id smallint PRIMARY KEY CHECK (id = 1),"
    " revision integer NOT NULL,"
    " opened_at timestamptz NOT NULL DEFAULT now())"
)
_OPEN = text(
    "INSERT INTO init_gate (id, revision) VALUES (1, :revision)"
    " ON CONFLICT (id) DO UPDATE SET revision = GREATEST(init_gate.revision, EXCLUDED.revision),"
    " opened_at = now()"
)
_OPENED_REVISION = text("SELECT revision FROM init_gate WHERE id = 1")
_POLL_INTERVAL_S = 2.0


async def open_gate(revision: int) -> None:
    engine = create_async_engine(db_env.async_database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(_CREATE)
            await connection.execute(_OPEN, {"revision": revision})
    finally:
        await engine.dispose()
    logger.info("init_gate_opened", revision=revision)


async def opened_revision() -> int | None:
    """The latest revision that opened the gate; None while none has, or the database is unreachable."""
    engine = create_async_engine(db_env.async_database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return await connection.scalar(_OPENED_REVISION)
    except (OSError, SQLAlchemyError) as error:  # no table yet, no database yet: both mean "not open"
        logger.info("init_gate_unreadable", error=type(error).__name__)
        return None
    finally:
        await engine.dispose()


async def wait_for_gate(
    revision: int,
    *,
    read: Callable[[], Awaitable[int | None]] = opened_revision,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    # No timeout of its own: the pod shows Init:0/1 for as long as init has not finished, which is
    # the state to see when a step has failed.
    while True:
        opened = await read()
        if opened is not None and opened >= revision:
            logger.info("init_gate_open", revision=revision, opened_revision=opened)
            return
        logger.info("waiting_for_init", revision=revision, opened_revision=opened)
        await sleep(_POLL_INTERVAL_S)
