"""A span per statement of the application engine, through the process's tracer provider (no-op until the app sets one).

From the same SQLAlchemy events as the metrics, with the same attributes (`_statements`). A statement gets a span only
inside traced work (a request, an activity): a health probe's ping or a startup query outside any span
would each start a trace of one span. Never a statement, a table, a parameter or an error's message
on a span: Postgres's messages quote the values they refused.
"""

from typing import Any

from opentelemetry import trace
from sqlalchemy import event
from sqlalchemy.engine import Engine, ExceptionContext

from . import _statements

_tracer = trace.get_tracer("mistralai_capabilities.postgres")

# Where a statement's span is kept between its events, on SQLAlchemy's per-statement context.
_SPAN = "_db_tracing_span"


def _before_cursor_execute(
    _conn: Any, _cursor: Any, statement: str, _parameters: Any, context: Any, _many: bool
) -> None:
    if context is None or not trace.get_current_span().get_span_context().is_valid:
        return
    operation = _statements.operation_name(context, statement)
    namespace = _statements.attributes.get("db.namespace")
    span = _tracer.start_span(
        f"{operation} {namespace}" if namespace else operation,
        kind=trace.SpanKind.CLIENT,
        attributes={**_statements.attributes, "db.operation.name": operation},
        record_exception=False,
        set_status_on_exception=False,
    )
    setattr(context, _SPAN, span)


def _after_cursor_execute(
    _conn: Any, _cursor: Any, _statement: str, _parameters: Any, context: Any, _many: bool
) -> None:
    span = getattr(context, _SPAN, None)
    if span is not None:
        span.end()
        setattr(context, _SPAN, None)


def _handle_error(exception_context: ExceptionContext) -> None:
    context = exception_context.execution_context
    span = getattr(context, _SPAN, None)
    if span is None:
        return
    setattr(context, _SPAN, None)
    error = exception_context.original_exception
    # A cancellation (`asyncio.CancelledError`) ends the span, but is not a failed statement.
    if isinstance(error, Exception):
        span.set_attributes(_statements.error_attributes(error))
        span.set_status(trace.Status(trace.StatusCode.ERROR))
    span.end()


def instrument(engine: Engine) -> None:
    """Trace `engine`'s statements."""
    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    event.listen(engine, "after_cursor_execute", _after_cursor_execute)
    event.listen(engine, "handle_error", _handle_error)
    _statements.observe(engine)
