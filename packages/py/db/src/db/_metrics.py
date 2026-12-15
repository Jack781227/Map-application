"""The database client's metrics, through the process's meter provider (no-op until the app sets one).

OpenTelemetry's database client metrics (`db.client.*`), from SQLAlchemy's own pool and engine
events, observe the application engine (`get_engine`) alone: the readiness engine connects per call
and has no pool to saturate. `postgres.connection.attempts`, this capability's own, counts both
engines' connection attempts, so a database that is down shows even once readiness has taken the
pods out of traffic: kubelet's probes keep connecting. Never a statement, a table or a URL as an
attribute.
"""

import asyncio
import time
from collections.abc import Callable, Iterable
from typing import Any

from opentelemetry.metrics import CallbackOptions, Observation, get_meter
from sqlalchemy import event
from sqlalchemy.engine import Engine, ExceptionContext
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import AsyncAdaptedQueuePool, NullPool, PoolProxiedConnection

from . import _statements

_meter = get_meter("mistralai_capabilities.postgres")

# Where a statement's start is kept between its events, on SQLAlchemy's per-statement context.
_START = "_db_metrics_start"
# There is one application pool, so its name is a constant.
_POOL = {"db.client.connection.pool.name": "application"}
_READINESS_POOL = {"db.client.connection.pool.name": "readiness"}
# Semconv's `db.client.*` duration buckets, 1 ms to 10 s.
_DURATION_BUCKETS = [0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10]

_observed: Engine | None = None


def _connection_count(_options: CallbackOptions) -> Iterable[Observation]:
    if _observed is None:
        return []
    pool = _observed.pool
    if not isinstance(pool, AsyncAdaptedQueuePool):
        return []
    return [
        Observation(pool.checkedin(), {**_POOL, "db.client.connection.state": "idle"}),
        Observation(pool.checkedout(), {**_POOL, "db.client.connection.state": "used"}),
    ]


_meter.create_observable_up_down_counter(
    "db.client.connection.count",
    callbacks=[_connection_count],
    unit="{connection}",
    description="Connections in the application pool, by whether a request holds them.",
)
_wait_time = _meter.create_histogram(
    "db.client.connection.wait_time",
    unit="s",
    description="Time a request waited for a connection from the application pool, opening one included.",
    # Semconv's `db.client.*` duration buckets.
    explicit_bucket_boundaries_advisory=_DURATION_BUCKETS,
)
_timeouts = _meter.create_counter(
    "db.client.connection.timeouts",
    unit="{timeout}",
    description="Requests that gave up waiting for a connection because the application pool was exhausted.",
)
_attempts = _meter.create_counter(
    "postgres.connection.attempts",
    unit="{attempt}",
    description=(
        "Checkouts that got a connection, or failed to open one (error.type): Postgres down, unreachable or"
        " refusing. A checkout that timed out on an exhausted pool counts in db.client.connection.timeouts."
    ),
)
_operation_duration = _meter.create_histogram(
    "db.client.operation.duration",
    unit="s",
    description="Statements sent to Postgres, by kind and outcome.",
    # Semconv's `db.client.*` duration buckets.
    explicit_bucket_boundaries_advisory=_DURATION_BUCKETS,
)


def _attempt(
    connect: Callable[[], PoolProxiedConnection],
    pool: dict[str, str],
    failures: tuple[type[BaseException], ...] = (Exception,),
) -> PoolProxiedConnection:
    """Check a connection out of `pool` through `connect`, counting the attempt and its failure."""
    try:
        connection = connect()
    except PoolTimeoutError:
        raise
    # Opening a connection failed (refused, unreachable, Postgres starting or out of slots): no
    # statement is sent, so `db.client.operation.duration` never sees a database that is down.
    except failures as error:
        _attempts.add(1, {**pool, **_statements.error_attributes(error)})
        raise
    _attempts.add(1, pool)
    return connection


class InstrumentedPool(AsyncAdaptedQueuePool):
    """The application pool, timing how long each checkout waits for a connection."""

    def connect(self) -> PoolProxiedConnection:
        start = time.perf_counter()
        try:
            connection = _attempt(super().connect, _POOL)
        except PoolTimeoutError:
            _timeouts.add(1, _POOL)
            raise
        _wait_time.record(time.perf_counter() - start, _POOL)
        return connection


class ReadinessPool(NullPool):
    """The readiness engine's pool: a connection per checkout, each attempt counted."""

    def connect(self) -> PoolProxiedConnection:
        # The probe's own deadline is the only thing that cancels it: a connection that did not open
        # in time, as when Postgres is unreachable and drops packets rather than refusing.
        return _attempt(super().connect, _READINESS_POOL, (Exception, asyncio.CancelledError))


def _before_cursor_execute(
    _conn: Any, _cursor: Any, _statement: str, _parameters: Any, context: Any, _many: bool
) -> None:
    if context is not None:
        setattr(context, _START, time.perf_counter())


def _after_cursor_execute(
    _conn: Any, _cursor: Any, statement: str, _parameters: Any, context: Any, _many: bool
) -> None:
    start = getattr(context, _START, None)
    if start is not None:
        _operation_duration.record(
            time.perf_counter() - start,
            {**_statements.attributes, "db.operation.name": _statements.operation_name(context, statement)},
        )


def _handle_error(exception_context: ExceptionContext) -> None:
    # No start: the failure came before any statement was sent (checking a connection out, say).
    context = exception_context.execution_context
    start = getattr(context, _START, None)
    if start is None or exception_context.statement is None:
        return
    error = exception_context.original_exception
    # SQLAlchemy reports a cancellation (`asyncio.CancelledError`) here too: it is not a failed statement.
    if not isinstance(error, Exception):
        return
    _operation_duration.record(
        time.perf_counter() - start,
        {
            **_statements.attributes,
            "db.operation.name": _statements.operation_name(context, exception_context.statement),
            **_statements.error_attributes(error),
        },
    )


def instrument(engine: Engine) -> None:
    """Record `engine`'s statements and observe its pool (built with `InstrumentedPool`)."""
    global _observed
    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    event.listen(engine, "after_cursor_execute", _after_cursor_execute)
    event.listen(engine, "handle_error", _handle_error)
    _observed = engine
    _statements.observe(engine)
