"""RunContext: the `ctx` experiments receive. snowbench/README.md explains how to use it.

It ties the pieces together:
  executor.py   run SQL on a session (bench or control)
  metrics.py    query ID -> numbers from query history
  results.py    RunRow, saved to a local JSONL file and the RUNS table; the batch's other rows
  warehouse.py  create / suspend / resume warehouses

Its surface is what experiments call: measure(), measure_async(), execute(),
use_warehouse(), scratch_schema and ctx.warehouses. Add to it when an experiment needs more.

open_context() builds one from .env. The runner (runner.py) then sets ctx.trial and
ctx.run_number before each exp.run().
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .executor import AsyncQuery, Executor, QueryError, QueryResult, connect
from .experiment import Experiment, Trial
from .metrics import Metrics
from .results import JsonlStore, ResultTables, RunRow, SnowflakeStore, Store
from .warehouse import Warehouses, ident

SCRATCH_SCHEMA = "SCRATCH"           # in the results database; see RunContext.scratch_schema

# Not RUNNING yet. Anything else has reached RUNNING or already finished or failed, so
# wait_until_running() returns. QUEUED_REPARING_WAREHOUSE is Snowflake's own spelling.
_BEFORE_RUNNING = frozenset({
    "QUEUED", "RESUMING_WAREHOUSE", "QUEUED_REPARING_WAREHOUSE",
    "QUEUED_REPAIRING_WAREHOUSE", "BLOCKED", "NO_DATA",
})


class PendingRun:
    """A query measure_async() submitted and has not recorded yet.

    wait_until_running() blocks until Snowflake reports it RUNNING. result() waits for it
    to finish and saves the one RUNS row for its step, the same as measure().
    """

    def __init__(self, ctx: RunContext, row: RunRow, started: float,
                 query: AsyncQuery | None, error: QueryError | None):
        self._ctx = ctx
        self._row = row
        self._started = started
        self._query = query
        self._error = error
        self._saved = False

    def wait_until_running(self, timeout_s: float = 60) -> None:
        """Block until the query is RUNNING, or has already finished or failed.

        A query that never got an id (Snowflake rejected it before submission) returns
        immediately; result() records that failure. Raises TimeoutError if it is still
        queued when timeout_s elapses."""
        if self._query is None:
            return
        deadline = time.monotonic() + timeout_s
        while True:
            status = self._query.status()
            if status not in _BEFORE_RUNNING:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"query {self._query.query_id} still {status} after {timeout_s}s")
            time.sleep(0.5)

    def result(self) -> RunRow:
        """Wait for the query to finish, then collect metrics and save one RUNS row.

        A failed query is saved and returned, not raised, same as measure(). Calling this
        again returns that row without saving a second one. client_wall_ms runs from the
        submission until this sees the query finish, so it includes anything the caller
        did in between; execution_ms still comes from query history."""
        if self._saved:
            return self._row
        row = self._row
        if self._error is not None:
            row.query_id, row.status, row.error_message = (
                self._error.query_id, "CLIENT_ERROR", str(self._error))
        elif self._query is not None:
            try:
                self._query.wait()
                row.query_id, row.status = self._query.query_id, "SUCCESS"
            except QueryError as exc:
                row.query_id = exc.query_id or self._query.query_id
                row.status, row.error_message = "CLIENT_ERROR", str(exc)
        row.client_wall_ms = round((time.perf_counter() - self._started) * 1000, 3)
        saved = self._ctx._record(row)
        self._saved = True
        return saved


@dataclass
class RunContext:
    bench: Executor                  # measured queries only
    warehouses: Warehouses           # control session
    metrics: Metrics                 # control session
    stores: list[Store]              # saved in order: JsonlStore first, then SnowflakeStore
    batch_id: str
    experiment_id: str
    control: Executor | None = None  # only so close() can close it
    tables: ResultTables | None = None  # the runner's EXPERIMENTS/TRIALS/BATCHES rows; None: JSONL only
    bench_warehouse: str | None = None  # set by use_warehouse()
    scratch: str | None = None       # "<database>.SCRATCH"; see scratch_schema
    _scratch_ready: bool = field(default=False, repr=False)
    # the runner sets these two before each exp.run()
    trial: Trial | None = None
    run_number: int = 0
    rows: list[RunRow] = field(default_factory=list)

    def measure(self, sql: str, params: Any = None, *, step: str = "main",
                extra: dict[str, Any] | None = None) -> RunRow:
        """Run one query on the bench session, collect its metrics and save one RUNS row.
        A failed query is saved as a failed row; the batch carries on."""
        row = self._new_row(step, extra)
        t0 = time.perf_counter()                                  # 1. execute
        try:
            row.query_id = self.bench.execute(sql, params, fetch=False).query_id
            row.status = "SUCCESS"
        except QueryError as exc:
            row.query_id, row.status, row.error_message = exc.query_id, "CLIENT_ERROR", str(exc)
        row.client_wall_ms = round((time.perf_counter() - t0) * 1000, 3)
        return self._record(row)

    def measure_async(self, sql: str, params: Any = None, *, step: str = "main",
                      extra: dict[str, Any] | None = None) -> PendingRun:
        """Submit one query on the bench session without waiting, and return a handle.

        The handle's wait_until_running() blocks until Snowflake reports the query RUNNING.
        result() waits for it to finish, then collects metrics and saves one RUNS row, the
        same as measure(). It counts as that step's one measurement. A failed query is saved
        as a failed row; the batch carries on. The run can keep using the bench session in
        between, which is how resize_live resizes a warehouse mid-scan."""
        row = self._new_row(step, extra)
        t0 = time.perf_counter()
        try:
            query = self.bench.execute_async(sql, params)
        except QueryError as exc:
            return PendingRun(self, row, t0, None, exc)
        row.query_id = query.query_id
        return PendingRun(self, row, t0, query, None)

    def execute(self, sql: str, params: Any = None) -> QueryResult:
        """Run SQL on the bench session WITHOUT recording it (priming, setup DDL)."""
        return self.bench.execute(sql, params)

    def use_warehouse(self, name: str) -> None:
        """Point the bench session at a warehouse."""
        n = ident(name)
        self.bench.execute(f"USE WAREHOUSE {n}")
        self.bench_warehouse = n

    @property
    def scratch_schema(self) -> str:
        """Fully qualified schema for tables an experiment builds itself, e.g.
        f"{ctx.scratch_schema}.MY_TABLE". Created on first use; drop your tables in
        teardown().

        It's transient with no Time Travel: dropped tables are gone at once instead of being
        kept (and billed as storage) for Snowflake's 7-day Fail-safe, which adds up when an
        experiment rebuilds big tables every batch. Nothing in it is backed up."""
        if self.scratch is None or self.control is None:
            raise RuntimeError("this ctx has no scratch schema (open it with open_context())")
        if not self._scratch_ready:
            self.control.execute(f"CREATE TRANSIENT SCHEMA IF NOT EXISTS {self.scratch} "
                                 "DATA_RETENTION_TIME_IN_DAYS = 0")
            self._scratch_ready = True
        return self.scratch

    def close(self) -> None:
        for session in (self.bench, self.control):
            if session is not None:
                session.close()

    def __enter__(self) -> RunContext:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _new_row(self, step: str, extra: dict[str, Any] | None) -> RunRow:
        if self.trial is None:
            raise RuntimeError("measure() can only be called from run()")
        if self.bench_warehouse is None:
            # Without this, the query would run on the session's default warehouse, which
            # for the runner's user is the control warehouse.
            raise RuntimeError("call ctx.use_warehouse() (normally in setup()) before measure()")
        if step not in self.trial.steps:
            # Step names are part of the dashboard contract, so a typo fails loudly.
            raise ValueError(f"step {step!r} is not one of {list(self.trial.steps)}")
        self._tag(step)
        return RunRow(batch_id=self.batch_id, experiment_id=self.experiment_id,
                      trial_id=f"{self.experiment_id}:{self.trial.label}",
                      run_number=self.run_number, step=step, extra=dict(extra or {}))

    def _record(self, row: RunRow) -> RunRow:
        if row.query_id:                                          # 2. wait for metrics
            row.update(self.metrics.collect(row.query_id))       # history's status wins
        for store in self.stores:                                 # 3. save the row
            store.save(row)
        self.rows.append(row)
        return row

    def _tag(self, step: str) -> None:
        # Labels the query in Snowflake's own history, so it can be found in Snowsight.
        tag = json.dumps({"app": "snowbench", "batch": self.batch_id, "exp": self.experiment_id,
                          "trial": self.trial.label, "run": self.run_number, "step": step},
                         separators=(",", ":"))
        self.bench.execute("ALTER SESSION SET QUERY_TAG = %s", (tag,))


def new_batch_id(experiment_id: str) -> str:
    """e.g. caching-20261120T140000Z-a1b2c3"""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{experiment_id}-{stamp}-{uuid.uuid4().hex[:6]}"


def open_context(experiment: Experiment, batch_id: str | None = None, *,
                 to_snowflake: bool = True, results_dir: str | Path = "results",
                 settings: Settings | None = None) -> RunContext:
    """Open the bench and control sessions and build a ctx for one batch of `experiment`.

    to_snowflake=False saves rows to the JSONL file only (no results tables needed). Use it as
    `with open_context(exp) as ctx:` so both sessions are closed afterwards."""
    settings = settings or Settings.from_env()
    control = connect("control", settings.control_warehouse, settings=settings)
    try:
        # No warehouse on bench: experiments pick it with ctx.use_warehouse(). The result
        # cache stays off unless the experiment is testing it.
        bench = connect("bench", settings=settings,
                        session_parameters={"USE_CACHED_RESULT": bool(experiment.result_cache)})
    except BaseException:
        control.close()
        raise
    stores: list[Store] = [JsonlStore(results_dir)]
    tables = None
    if to_snowflake:
        stores.append(SnowflakeStore(control, settings.database, settings.schema))
        tables = ResultTables(control, settings.database, settings.schema)
    return RunContext(bench=bench,
                      warehouses=Warehouses(control, settings.control_warehouse),
                      metrics=Metrics(control, settings.database),
                      stores=stores,
                      batch_id=batch_id or new_batch_id(experiment.id),
                      experiment_id=experiment.id,
                      control=control,
                      tables=tables,
                      scratch=f"{settings.database}.{SCRATCH_SCHEMA}")
