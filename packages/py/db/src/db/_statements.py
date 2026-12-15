"""What OpenTelemetry's database conventions read off a statement, for both its metrics and its spans.

Never a statement, a table, a parameter or an error's message: Postgres's messages quote the values
they refused.
"""

import re
from typing import Any

from sqlalchemy.engine import Engine

_OPERATIONS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
# Raw SQL's tokens, a comment or a quoted string whole so no keyword is read out of one.
_TOKENS = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\$(\w*)\$.*?\$\1\$|[()]|\w+", re.DOTALL)

# What every statement carries: the database system and, once `observe` knows it, the database's name.
attributes: dict[str, str] = {"db.system.name": "postgresql"}


def observe(engine: Engine) -> None:
    """Name `engine`'s database on every statement."""
    if engine.url.database:
        attributes["db.namespace"] = engine.url.database


def _keyword(statement: str) -> str:
    # A statement's top-level keyword, past any comment and any leading `WITH` clause.
    depth = 0
    after_with = False
    for token in _TOKENS.finditer(statement):
        word = token[0]
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
        elif depth == 0 and word[0].isalpha():
            word = word.upper()
            if word in _OPERATIONS:
                return word
            if not after_with and word != "WITH":
                return "OTHER"
            after_with = True
    return "OTHER"


def operation_name(context: Any, statement: str) -> str:
    """SQLAlchemy's own reading of a statement it built; the statement's keyword for raw SQL."""
    if context is not None:
        if context.isinsert:
            return "INSERT"
        if context.isupdate:
            return "UPDATE"
        if context.isdelete:
            return "DELETE"
        compiled = context.compiled
        if compiled is not None and not context.is_text:
            return "SELECT" if getattr(compiled.statement, "is_select", False) else "OTHER"
    return _keyword(statement)


def error_attributes(error: BaseException) -> dict[str, str]:
    """Postgres's SQLSTATE when it refused the statement (`23505`), else the client's exception class."""
    sqlstate = getattr(error, "sqlstate", None)
    if isinstance(sqlstate, str) and len(sqlstate) == 5:
        return {"db.response.status_code": sqlstate, "error.type": sqlstate}
    return {"error.type": type(error).__qualname__}
