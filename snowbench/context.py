"""RunContext: the `ctx` experiments receive. It ties the pieces together:

  step 1  executor.py   run SQL on a session                       (TODO)
  step 2  metrics.py    query ID -> numbers from query history     (TODO)
  step 3  results.py    RunRow + save to a local JSONL file        (written)
  step 4  results.py    save to the RUNS table                     (TODO)
  step 5  warehouse.py  ensure / suspend / resume warehouses       (TODO)

Build them in that order: with steps 1-3 done, measure() works end to end and saves to the
JSONL file only.

Its surface is what the experiment template calls: measure(), execute(), use_warehouse()
and warehouses.ensure()/suspend(). Add to it when an experiment needs more.

Left to the runner: opening the bench and control sessions, turning the result cache off on
bench (ALTER SESSION SET USE_CACHED_RESULT = FALSE, unless the experiment sets
result_cache), and setting ctx.trial / ctx.run_number before each exp.run().
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from .executor import Executor, QueryError, QueryResult
from .experiment import Trial
from .metrics import Metrics
from .results import RunRow, Store
from .warehouse import Warehouses, ident


@dataclass
class RunContext:
    bench: Executor                  # measured queries only
    warehouses: Warehouses           # control session
    metrics: Metrics                 # control session
    stores: list[Store]              # saved in order: JsonlStore first, then SnowflakeStore
    batch_id: str
    experiment_id: str
    # the runner sets these two before each exp.run()
    trial: Trial | None = None
    run_number: int = 0
    rows: list[RunRow] = field(default_factory=list)

    def measure(self, sql: str, params: Any = None, *, step: str = "main",
                extra: dict[str, Any] | None = None) -> RunRow:
        """Run one query on the bench session, collect its metrics and save one RUNS row.
        A failed query is saved as a failed row; the batch carries on."""
        if self.trial is None:
            raise RuntimeError("measure() can only be called from run()")
        if step not in self.trial.steps:
            # Step names are part of the dashboard contract, so a typo fails loudly.
            raise ValueError(f"step {step!r} is not one of {list(self.trial.steps)}")

        row = RunRow(batch_id=self.batch_id, experiment_id=self.experiment_id,
                     trial_id=f"{self.experiment_id}:{self.trial.label}",
                     run_number=self.run_number, step=step, extra=dict(extra or {}))
        self._tag(step)

        t0 = time.perf_counter()                                  # 1. execute
        try:
            row.query_id = self.bench.execute(sql, params, fetch=False).query_id
            row.status = "SUCCESS"
        except QueryError as exc:
            row.query_id, row.status, row.error_message = exc.query_id, "CLIENT_ERROR", str(exc)
        row.client_wall_ms = round((time.perf_counter() - t0) * 1000, 3)

        if row.query_id:                                          # 2. wait for metrics
            row.update(self.metrics.collect(row.query_id))       # history's status wins

        for store in self.stores:                                 # 3. save the row
            store.save(row)
        self.rows.append(row)
        return row

    def execute(self, sql: str, params: Any = None) -> QueryResult:
        """Run SQL on the bench session WITHOUT recording it (priming, setup DDL)."""
        return self.bench.execute(sql, params)

    def use_warehouse(self, name: str) -> None:
        """Point the bench session at a warehouse."""
        self.bench.execute(f"USE WAREHOUSE {ident(name)}")

    def _tag(self, step: str) -> None:
        # Labels the query in Snowflake's own history, so it can be found in Snowsight.
        tag = json.dumps({"app": "snowbench", "batch": self.batch_id, "exp": self.experiment_id,
                          "trial": self.trial.label, "run": self.run_number, "step": step},
                         separators=(",", ":"))
        self.bench.execute("ALTER SESSION SET QUERY_TAG = %s", (tag,))
