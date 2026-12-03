"""A server-side timeout for the Neo4j reads done for one caller (ADR
public-mcp/0001 D20).

`asyncio.wait_for` cancelling a coroutine closes the driver's session, but the
query keeps running in Neo4j until it finishes. A transaction timeout makes
Neo4j itself stop it. The MCP's tools set one for everything they read
(`neo4j_query_timeout`), and `user_repo` passes every read through `timed`,
which, with none set (the HTTP routes), hands the query back unchanged.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from neo4j import Query

_timeout: ContextVar[float | None] = ContextVar("neo4j_query_timeout", default=None)


def timed(query: str) -> str | Query:
    """`query` with the current caller's timeout, or as it is without one."""
    seconds = _timeout.get()
    if seconds is None:
        return query
    return Query(query, timeout=seconds)  # type: ignore[arg-type]


@contextmanager
def neo4j_query_timeout(seconds: float) -> Iterator[None]:
    """Every `timed` read in this context (and the tasks it starts) is stopped
    by Neo4j after `seconds`."""
    token = _timeout.set(seconds)
    try:
        yield
    finally:
        _timeout.reset(token)


def is_transaction_timeout(error: Exception) -> bool:
    """Whether a Neo4j error is the server stopping a transaction for its
    timeout (`TransactionTimedOut`, `...TimedOutClientConfiguration`)."""
    return "TransactionTimedOut" in (getattr(error, "code", None) or "")
