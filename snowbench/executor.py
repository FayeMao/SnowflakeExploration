"""The only module that talks to Snowflake.

An Executor wraps one Snowflake session. The runner opens two:
  bench    measured queries (and priming) only, on the warehouse under test
  control  everything else: warehouse commands, metric lookups, result inserts
Keeping them apart means looking up metrics never warms or bills the warehouse being measured.

Everything else takes an Executor, so tests can hand it a fake one (tests/fakes.py).

Check a connection by hand:
  python -c "from snowbench.executor import connect; print(connect('bench').execute('SELECT CURRENT_USER(), CURRENT_ROLE()'))"
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings

log = logging.getLogger(__name__)


@dataclass
class QueryResult:
    query_id: str | None
    rows: list[dict[str, Any]] = field(default_factory=list)   # keys are UPPERCASE column names


class QueryError(Exception):
    """A query Snowflake rejected or that failed while running."""

    def __init__(self, message: str, query_id: str | None = None):
        super().__init__(message)
        self.query_id = query_id


class AsyncQuery(Protocol):
    """A statement submitted with execute_async. Status names match Snowflake's."""

    query_id: str

    def status(self) -> str:
        """RUNNING, QUEUED, SUCCESS, FAILED_WITH_ERROR, ..."""

    def wait(self) -> None:
        """Block until the query finishes. Raises QueryError if it failed."""


class Executor(Protocol):
    name: str

    def execute(self, sql: str, params: Any = None, fetch: bool = True) -> QueryResult: ...

    def execute_async(self, sql: str, params: Any = None) -> AsyncQuery: ...

    def close(self) -> None: ...


class SnowflakeExecutor:
    def __init__(self, conn, name: str):
        self.conn = conn
        self.name = name          # "bench" or "control", for log messages

    def execute(self, sql: str, params: Any = None, fetch: bool = True) -> QueryResult:
        """Run one statement and wait for it to finish. params fill %s placeholders.

        fetch=False is for measured queries: pulling rows into Python would add transfer
        time to the measurement, so none are returned."""
        from snowflake.connector import DictCursor
        from snowflake.connector.errors import ProgrammingError

        log.debug("[%s] %s", self.name, " ".join(sql.split())[:160])
        try:
            with self.conn.cursor(DictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall() if (fetch and cur.description) else []
                return QueryResult(cur.sfqid, list(rows))
        except ProgrammingError as exc:
            # Callers only ever see QueryError, so nothing else imports the connector.
            raise QueryError(str(exc), exc.sfqid) from exc

    def execute_async(self, sql: str, params: Any = None) -> "SnowflakeAsyncQuery":
        """Submit one statement and return without waiting for it. The connector's execute_async.

        Nothing is fetched. status() and wait() poll Snowflake's query-status endpoint, so a
        long result never adds transfer time."""
        from snowflake.connector import DictCursor
        from snowflake.connector.errors import ProgrammingError

        log.debug("[%s] async %s", self.name, " ".join(sql.split())[:160])
        try:
            with self.conn.cursor(DictCursor) as cur:
                cur.execute_async(sql, params)
                query_id = cur.sfqid
        except ProgrammingError as exc:
            raise QueryError(str(exc), exc.sfqid) from exc
        if not query_id:
            raise QueryError("async query was submitted without a query id")
        return SnowflakeAsyncQuery(self.conn, query_id)

    def close(self) -> None:
        self.conn.close()


class SnowflakeAsyncQuery:
    def __init__(self, conn, query_id: str):
        self.conn = conn
        self.query_id = query_id

    def status(self) -> str:
        from snowflake.connector.errors import ProgrammingError

        try:
            return self.conn.get_query_status(self.query_id).name
        except ProgrammingError as exc:
            raise QueryError(str(exc), getattr(exc, "sfqid", None) or self.query_id) from exc

    def wait(self) -> None:
        """Block until the query finishes. Raises QueryError if Snowflake reports it failed."""
        from snowflake.connector.errors import ProgrammingError

        delay = 0.5
        try:
            while self.conn.is_still_running(
                    self.conn.get_query_status_throw_if_error(self.query_id)):
                time.sleep(delay)
                delay = min(delay * 2, 5)
        except ProgrammingError as exc:
            raise QueryError(str(exc), getattr(exc, "sfqid", None) or self.query_id) from exc


def connect(name: str, warehouse: str | None = None, *,
            session_parameters: dict[str, Any] | None = None,
            settings: Settings | None = None) -> SnowflakeExecutor:
    """Open one session with the settings in .env.

    The runner opens connect("control", settings.control_warehouse) and connect("bench")
    with no warehouse: experiments pick the bench warehouse in setup()."""
    import snowflake.connector

    settings = settings or Settings.from_env()
    conn = snowflake.connector.connect(**settings.connect_kwargs(warehouse),
                                       session_parameters=session_parameters or {})
    return SnowflakeExecutor(conn, name)
