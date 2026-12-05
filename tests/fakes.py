"""A fake Snowflake for the tests: no account, no network.

FakeSnowflake hands out two executors, `bench` and `control`, that share one log of every
statement and the session that ran it. It understands just enough SQL to drive ctx:

  bench SELECT / WITH          -> a new query id; metrics scale with HASH_AGG column count
                                  (except history's BYTES_SCANNED, which is TABLE_BYTES)
  bench execute_async          -> the same, but the query stays RUNNING until its wait().
                                  status() says QUEUED for `async_queued_checks` polls first
  QUERY_HISTORY_BY_USER        -> a history row for that id (optionally RUNNING for a while)
  GET_QUERY_OPERATOR_STATS     -> operator totals for that id (optionally failing)
  CREATE/ALTER/DROP WAREHOUSE  -> per-warehouse state and size
  SHOW WAREHOUSES LIKE '...'   -> every warehouse matching the pattern ("_" is a wildcard)
  INSERT INTO ...RUNS          -> a dict per row in `runs`
  MERGE INTO ...EXPERIMENTS / TRIALS, INSERT INTO / UPDATE ...BATCHES
                               -> `experiments`, `trials` and `batches`, dicts keyed by id

It also copies the Snowflake behaviour ctx's rules exist for: both sessions start on the
user's default warehouse (the control one), CREATE WAREHOUSE makes the new warehouse current
for the creating session, and suspending a suspended warehouse is an error.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from snowbench.context import RunContext
from snowbench.executor import QueryError, QueryResult
from snowbench.metrics import Metrics
from snowbench.results import JsonlStore, ResultTables, SnowflakeStore
from snowbench.warehouse import Warehouses

CTRL_WH = "SNOWBENCH_CTRL_WH"
TABLE_BYTES = 160_000                 # history's BYTES_SCANNED for every query
HISTORY_SIZE = {"XSMALL": "X-Small", "SMALL": "Small", "MEDIUM": "Medium", "LARGE": "Large",
                "XLARGE": "X-Large"}


@dataclass
class Entry:
    session: str
    sql: str                       # whitespace collapsed
    params: Any
    warehouse: str | None          # the session's current warehouse when it ran


@dataclass
class _Query:
    sql: str
    warehouse: str
    failed: bool = False
    history_polls: int = 0
    async_running: bool = False      # execute_async: RUNNING until wait()
    queued_left: int = 0             # status() says QUEUED this many times first
    status_checks: int = 0


class FakeExecutor:
    def __init__(self, fake: FakeSnowflake, name: str):
        self.fake = fake
        self.name = name
        self.closed = False

    def execute(self, sql, params=None, fetch=True):
        return self.fake.handle(self.name, sql, params)

    def execute_async(self, sql, params=None):
        return self.fake.submit_async(self.name, sql, params)

    def close(self):
        self.closed = True


class FakeAsyncQuery:
    def __init__(self, fake: FakeSnowflake, query_id: str):
        self.fake = fake
        self.query_id = query_id

    def status(self) -> str:
        q = self.fake.queries[self.query_id]
        q.status_checks += 1
        if q.async_running and q.queued_left > 0:
            q.queued_left -= 1
            return "QUEUED"
        if q.async_running:
            return "RUNNING"
        if q.failed:
            return "FAILED_WITH_ERROR"
        return "SUCCESS"

    def wait(self) -> None:
        q = self.fake.queries[self.query_id]
        q.async_running = False
        if q.failed:
            raise QueryError("SQL compilation error: invalid identifier", self.query_id)


@dataclass
class FakeSnowflake:
    history_polls_before_done: int = 0   # history says RUNNING this many times first
    suspend_polls: int = 0               # SHOW says SUSPENDING this many times after a suspend
    fail_operator_stats: bool = False
    fail_sql: str | None = None          # bench queries containing this fail...
    failed_query_has_id: bool = True     # ...after getting a query id (False: rejected outright)
    async_queued_checks: int = 0         # execute_async status() says QUEUED this many times first
    log: list[Entry] = field(default_factory=list)
    warehouses: dict[str, dict] = field(default_factory=dict)
    queries: dict[str, _Query] = field(default_factory=dict)
    runs: list[dict] = field(default_factory=list)
    experiments: dict[str, dict] = field(default_factory=dict)
    trials: dict[str, dict] = field(default_factory=dict)
    batches: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self):
        self.current = {"bench": CTRL_WH, "control": CTRL_WH}
        self.query_tag: dict[str, str] = {}
        self.warehouses.setdefault(CTRL_WH, {"state": "STARTED", "size": "XSMALL", "lag": 0})
        self.bench = FakeExecutor(self, "bench")
        self.control = FakeExecutor(self, "control")

    # ---- helpers for assertions ------------------------------------------------------
    def statements(self, session: str | None = None) -> list[str]:
        return [e.sql for e in self.log if session in (None, e.session)]

    def add_warehouse(self, name: str, state: str = "SUSPENDED", size: str = "XSMALL") -> None:
        self.warehouses[name] = {"state": state, "size": size, "lag": 0}

    # ---- the fake ----------------------------------------------------------------------
    def handle(self, session: str, sql: str, params: Any) -> QueryResult:
        s = " ".join(sql.split())
        u = s.upper()
        self.log.append(Entry(session, s, params, self.current[session]))

        if "QUERY_HISTORY_BY_USER" in u:
            return QueryResult("q-history", [self._history(params[0])])
        if "GET_QUERY_OPERATOR_STATS" in u:
            if self.fail_operator_stats:
                raise QueryError("Insufficient privileges to operate on warehouse", "q-operators")
            return QueryResult("q-operators", [self._operators(params[0])])
        if u.startswith("SHOW WAREHOUSES"):
            pattern = re.search(r"LIKE '([^']+)'", s).group(1).upper()
            rx = re.compile("^" + re.escape(pattern).replace("_", ".").replace("%", ".*") + "$")
            return QueryResult("q-show", [{"name": n, "state": self._state(n), "size": w["size"]}
                                          for n, w in self.warehouses.items() if rx.match(n)])
        if u.startswith("CREATE WAREHOUSE"):
            name = re.match(r"CREATE WAREHOUSE (?:IF NOT EXISTS )?(\w+)", u).group(1)
            size = re.search(r"WAREHOUSE_SIZE = (\w+)", u).group(1)
            state = "SUSPENDED" if "INITIALLY_SUSPENDED = TRUE" in u else "STARTED"
            self.warehouses.setdefault(name, {"state": state, "size": size, "lag": 0})
            self.current[session] = name   # what Snowflake does, and why ensure() USEs after
            return QueryResult(None)
        if u.startswith("USE WAREHOUSE"):
            self.current[session] = u.split()[2]
            return QueryResult(None)
        if u.startswith("ALTER WAREHOUSE"):
            return self._alter_warehouse(u)
        if u.startswith("DROP WAREHOUSE"):
            self.warehouses.pop(u.split()[-1], None)
            return QueryResult(None)
        if u.startswith("ALTER SESSION SET QUERY_TAG"):
            self.query_tag[session] = params[0]
            return QueryResult(None)
        if u.startswith("INSERT INTO") and ".RUNS " in u:
            columns = re.search(r"\(([^)]*)\) SELECT", s).group(1).split(", ")
            self.runs.append(dict(zip(columns, params)))
            return QueryResult("q-insert")
        if u.startswith("MERGE INTO"):
            # the values are the USING subquery's "%s AS NAME" columns, in order
            names = re.findall(r"%s\) AS (\w+)|%s AS (\w+)", s)
            row = {(a or b).lower(): v for (a, b), v in zip(names, params)}
            table, key = ((self.trials, "trial_id") if ".TRIALS " in u
                          else (self.experiments, "experiment_id"))
            table.setdefault(row[key], {}).update(row)
            return QueryResult("q-merge")
        if u.startswith("INSERT INTO") and ".BATCHES " in u:
            columns = re.search(r"\(([^)]*)\) SELECT", s).group(1).lower().split(", ")
            row = dict(zip(columns, params))          # STARTED_AT is CURRENT_TIMESTAMP()
            self.batches[row["batch_id"]] = {**row, "finished": False}
            return QueryResult("q-insert")
        if u.startswith("UPDATE") and ".BATCHES " in u:
            self.batches[params[1]].update(status=params[0], finished=True)
            return QueryResult("q-update")
        if session == "bench" and u.startswith(("SELECT", "WITH")):
            return self._bench_query(s)
        return QueryResult(None)

    def _alter_warehouse(self, u: str) -> QueryResult:
        name = u.split()[2]
        wh = self.warehouses.get(name)
        if wh is None:
            raise QueryError(f"Warehouse '{name}' does not exist or not authorized.")
        if u.endswith(" SUSPEND"):
            if self._state(name) == "SUSPENDED":
                raise QueryError(f"Invalid state. Warehouse '{name}' cannot be suspended.")
            wh["state"], wh["lag"] = "SUSPENDED", self.suspend_polls
        elif u.endswith("RESUME IF SUSPENDED"):
            wh["state"], wh["lag"] = "STARTED", 0
        elif "SET WAREHOUSE_SIZE" in u:
            wh["size"] = re.search(r"WAREHOUSE_SIZE = (\w+)", u).group(1)
        return QueryResult(None)

    def _state(self, name: str) -> str:
        wh = self.warehouses[name]
        if wh["state"] == "SUSPENDED" and wh["lag"] > 0:
            wh["lag"] -= 1
            return "SUSPENDING"
        return wh["state"]

    def _bench_query(self, s: str) -> QueryResult:
        wh = self.current["bench"]
        failed = bool(self.fail_sql and self.fail_sql.upper() in s.upper())
        if failed and not self.failed_query_has_id:
            raise QueryError("SQL compilation error: syntax error")
        qid = f"q{len(self.queries) + 1}"
        self.queries[qid] = _Query(s, wh, failed)
        self.warehouses[wh]["state"] = "STARTED"
        if failed:
            raise QueryError("SQL compilation error: invalid identifier", qid)
        return QueryResult(qid)

    def submit_async(self, session: str, sql: str, params: Any) -> FakeAsyncQuery:
        """A bench query that stays RUNNING until the handle's wait(), like execute_async."""
        s = " ".join(sql.split())
        self.log.append(Entry(session, s, params, self.current[session]))
        failed = bool(self.fail_sql and self.fail_sql.upper() in s.upper())
        if failed and not self.failed_query_has_id:
            raise QueryError("SQL compilation error: syntax error")
        wh = self.current[session]
        qid = f"q{len(self.queries) + 1}"
        # Rejected SQL never starts. Accepted SQL stays RUNNING until wait().
        self.queries[qid] = _Query(s, wh, failed, async_running=not failed,
                                   queued_left=0 if failed else self.async_queued_checks)
        self.warehouses[wh]["state"] = "STARTED"
        return FakeAsyncQuery(self, qid)

    @staticmethod
    def _columns(sql: str) -> int:
        m = re.search(r"HASH_AGG\((.*?)\) FROM", sql, re.I)
        return len(m.group(1).split(",")) if m else 1

    def _history(self, qid: str) -> dict:
        q = self.queries[qid]
        q.history_polls += 1
        n = self._columns(q.sql)
        if q.async_running:
            status = "RUNNING"
        elif q.failed:
            status = "FAILED_WITH_ERROR"
        elif q.history_polls <= self.history_polls_before_done:
            status = "RUNNING"
        else:
            status = "SUCCESS"
        return {
            "EXECUTION_STATUS": status,
            "ERROR_MESSAGE": "invalid identifier" if q.failed else None,
            "WAREHOUSE_NAME": q.warehouse,
            "WAREHOUSE_SIZE": HISTORY_SIZE[self.warehouses[q.warehouse]["size"]],
            "WAREHOUSE_TYPE": "STANDARD", "START_TIME": None, "END_TIME": None,
            "TOTAL_ELAPSED_TIME": 1100 * n, "COMPILATION_TIME": 100, "EXECUTION_TIME": 1000 * n,
            "QUEUED_PROVISIONING_TIME": 0, "QUEUED_OVERLOAD_TIME": 0,
            # whole micro-partitions, like Snowflake's history: the same for any columns
            "BYTES_SCANNED": TABLE_BYTES, "ROWS_PRODUCED": 1,
        }

    def _operators(self, qid: str) -> dict:
        n = self._columns(self.queries[qid].sql)
        return {"BYTES_SCANNED": 10_000 * n, "PARTITIONS_SCANNED": 40, "PARTITIONS_TOTAL": 50,
                "BYTES_SPILLED_LOCAL": 0, "BYTES_SPILLED_REMOTE": 0,
                "CACHE_WEIGHTED": 0.25 * 10_000 * n, "CACHE_BYTES": 10_000 * n, "CACHE_MAX": 0.25}


def make_context(fake: FakeSnowflake, results_dir, experiment_id: str = "template",
                 batch_id: str = "b1", metrics_timeout_s: float = 90) -> RunContext:
    """A RunContext wired the way open_context() wires a real one, but on the fake."""
    return RunContext(bench=fake.bench,
                      warehouses=Warehouses(fake.control, CTRL_WH),
                      metrics=Metrics(fake.control, "SNOWBENCH", timeout_s=metrics_timeout_s),
                      stores=[JsonlStore(results_dir),
                              SnowflakeStore(fake.control, "SNOWBENCH", "RESULTS")],
                      batch_id=batch_id, experiment_id=experiment_id, control=fake.control,
                      tables=ResultTables(fake.control, "SNOWBENCH", "RESULTS"),
                      scratch="SNOWBENCH.SCRATCH")
