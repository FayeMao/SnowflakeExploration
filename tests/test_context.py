"""ctx against the fake Snowflake: measuring, metrics, saving and warehouses."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import fields
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from snowbench.executor import QueryError
from snowbench.experiment import Trial
from snowbench.metrics import estimate_credits, pct_scanned_from_cache
from snowbench.results import JsonlStore, RunRow, SnowflakeStore

from .fakes import CTRL_WH, TABLE_BYTES, FakeSnowflake, make_context

BENCH_WH = "SNOWBENCH_WH_TEMPLATE"
SQL = "SELECT HASH_AGG(L_ORDERKEY, L_PARTKEY) FROM LINEITEM"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture
def fake():
    f = FakeSnowflake()
    f.add_warehouse(BENCH_WH)
    return f


@pytest.fixture
def ctx(fake, tmp_path):
    c = make_context(fake, tmp_path)
    c.use_warehouse(BENCH_WH)
    c.trial, c.run_number = Trial("two_cols", {}), 1
    return c


def jsonl_rows(tmp_path, batch_id="b1"):
    return [json.loads(line) for line in (tmp_path / f"{batch_id}.jsonl").read_text().splitlines()]


# ---- measure ---------------------------------------------------------------------------

def test_measure_saves_one_row_with_metrics(ctx, fake, tmp_path):
    row = ctx.measure(SQL, extra={"columns": 2})

    assert row.trial_id == "template:two_cols" and row.run_number == 1 and row.step == "main"
    assert row.status == "SUCCESS" and row.query_id == "q1"
    assert row.warehouse_name == BENCH_WH and row.warehouse_size == "X-Small"
    assert row.warehouse_type == "STANDARD"
    assert row.execution_ms == 2000 and row.bytes_scanned == 20_000
    assert row.partitions_scanned == 40 and row.partitions_total == 50
    assert row.pct_scanned_from_cache == 25.0
    assert row.estimated_credits == estimate_credits("X-Small", 2000)
    assert row.client_wall_ms is not None
    assert ctx.rows == [row]

    (saved,) = jsonl_rows(tmp_path)
    assert saved["run_id"] == row.run_id and saved["extra"] == {"columns": 2}
    (inserted,) = fake.runs
    assert inserted["run_id"] == row.run_id and json.loads(inserted["extra"]) == {"columns": 2}


def test_measured_query_runs_on_bench_and_everything_else_on_control(ctx, fake):
    ctx.measure(SQL)

    bench = [e for e in fake.log if e.session == "bench"]
    assert [e.sql.split()[0] for e in bench] == ["USE", "ALTER", "SELECT"]
    assert bench[-1].warehouse == BENCH_WH
    control = fake.statements("control")
    assert any("QUERY_HISTORY_BY_USER" in s for s in control)
    assert any("GET_QUERY_OPERATOR_STATS" in s for s in control)
    assert any(s.startswith("INSERT INTO SNOWBENCH.RESULTS.RUNS") for s in control)
    assert all(e.warehouse == CTRL_WH for e in fake.log if e.session == "control")


def test_query_tag_labels_the_measured_query(ctx, fake):
    ctx.run_number = 2
    ctx.measure(SQL)
    assert json.loads(fake.query_tag["bench"]) == {
        "app": "snowbench", "batch": "b1", "exp": "template", "trial": "two_cols",
        "run": 2, "step": "main"}


def test_failed_query_is_saved_and_the_batch_carries_on(ctx, fake, tmp_path):
    fake.fail_sql = "BROKEN"
    failed = ctx.measure("SELECT HASH_AGG(BROKEN) FROM LINEITEM")
    ok = ctx.measure(SQL)

    assert failed.status == "FAILED_WITH_ERROR"      # history's status beats CLIENT_ERROR
    assert failed.error_message == "invalid identifier" and failed.query_id == "q1"
    assert ok.status == "SUCCESS"
    assert [r["status"] for r in jsonl_rows(tmp_path)] == ["FAILED_WITH_ERROR", "SUCCESS"]
    assert len(fake.runs) == 2


def test_query_rejected_without_an_id_is_a_client_error(ctx, fake):
    fake.fail_sql, fake.failed_query_has_id = "BROKEN", False
    row = ctx.measure("SELECT BROKEN")

    assert row.status == "CLIENT_ERROR" and row.query_id is None
    assert "syntax error" in row.error_message
    assert not any("QUERY_HISTORY" in s for s in fake.statements("control"))
    assert len(fake.runs) == 1


def test_history_is_polled_until_the_status_is_final(ctx, fake):
    fake.history_polls_before_done = 2
    row = ctx.measure(SQL)
    assert row.status == "SUCCESS"
    assert sum("QUERY_HISTORY_BY_USER" in s for s in fake.statements("control")) == 3


def test_history_timeout_still_saves_the_row(fake, tmp_path, caplog):
    fake.history_polls_before_done = 99
    ctx = make_context(fake, tmp_path, metrics_timeout_s=0)
    ctx.use_warehouse(BENCH_WH)
    ctx.trial = Trial("t", {})
    with caplog.at_level(logging.WARNING):
        row = ctx.measure(SQL)
    assert row.status == "RUNNING" and "not final" in caplog.text
    assert len(fake.runs) == 1


def test_operator_stats_failure_keeps_the_history_metrics(ctx, fake, caplog):
    fake.fail_operator_stats = True
    with caplog.at_level(logging.WARNING):
        row = ctx.measure(SQL)
    assert row.execution_ms == 2000
    assert row.bytes_scanned == TABLE_BYTES                    # history's, as the fallback
    assert row.partitions_scanned is None and row.pct_scanned_from_cache is None
    assert "GET_QUERY_OPERATOR_STATS failed" in caplog.text


def test_bytes_scanned_comes_from_the_table_scans_not_history(ctx):
    # History reports whole micro-partitions; the scans report the columns actually read.
    one = ctx.measure("SELECT HASH_AGG(L_ORDERKEY) FROM LINEITEM")
    four = ctx.measure("SELECT HASH_AGG(A, B, C, D) FROM LINEITEM")
    assert (one.bytes_scanned, four.bytes_scanned) == (10_000, 40_000)


def test_measure_refuses_bad_calls_before_touching_snowflake(fake, tmp_path):
    ctx = make_context(fake, tmp_path)
    with pytest.raises(RuntimeError, match="only be called from run"):
        ctx.measure(SQL)
    ctx.trial = Trial("t", {}, steps=("before", "after"))
    with pytest.raises(RuntimeError, match="use_warehouse"):
        ctx.measure(SQL, step="before")
    ctx.use_warehouse(BENCH_WH)
    with pytest.raises(ValueError, match="not one of"):
        ctx.measure(SQL)                              # "main" isn't one of this trial's steps
    assert fake.statements("bench") == [f"USE WAREHOUSE {BENCH_WH}"]
    assert ctx.measure(SQL, step="after").step == "after"


# ---- measure_async ---------------------------------------------------------------------

def test_measure_async_saves_one_row_when_the_query_finishes(ctx, fake, tmp_path):
    pending = ctx.measure_async(SQL, ("1998-01-01",), extra={"columns": 2})

    assert ctx.rows == [] and fake.runs == []
    assert not any("QUERY_HISTORY" in s for s in fake.statements())
    submitted = [e for e in fake.log if e.session == "bench" and e.sql == SQL]
    assert submitted[-1].params == ("1998-01-01",) and submitted[-1].warehouse == BENCH_WH
    assert fake.queries["q1"].async_running

    pending.wait_until_running()
    assert fake.queries["q1"].async_running          # still running; nothing recorded yet
    row = pending.result()

    assert row is pending.result()                   # a second call is the same measurement
    assert row.trial_id == "template:two_cols" and row.step == "main" and row.status == "SUCCESS"
    assert row.query_id == "q1" and row.execution_ms == 2000 and row.bytes_scanned == 20_000
    assert row.pct_scanned_from_cache == 25.0
    assert row.estimated_credits == estimate_credits("X-Small", 2000)
    assert row.client_wall_ms is not None and row.extra == {"columns": 2}
    assert ctx.rows == [row]
    assert not fake.queries["q1"].async_running
    (saved,) = jsonl_rows(tmp_path)
    assert saved["run_id"] == row.run_id and saved["extra"] == {"columns": 2}
    assert len(fake.runs) == 1


def test_measure_async_lets_another_measurement_run_while_it_is_in_flight(ctx, fake):
    ctx.trial = Trial("live", {}, steps=("in_flight", "resize"))
    pending = ctx.measure_async(SQL, step="in_flight", extra={"from_size": "XS"})
    pending.wait_until_running()

    resize = ctx.measure(f"ALTER WAREHOUSE {BENCH_WH} SET WAREHOUSE_SIZE = MEDIUM", step="resize")
    in_flight = pending.result()

    assert [r.step for r in ctx.rows] == ["resize", "in_flight"]
    assert resize.status == "SUCCESS" and in_flight.status == "SUCCESS"
    assert in_flight.extra == {"from_size": "XS"} and in_flight.query_id == "q1"
    assert len(fake.runs) == 2


def test_measure_async_waits_until_snowflake_reports_running(ctx, fake):
    fake.async_queued_checks = 2
    pending = ctx.measure_async(SQL)
    pending.wait_until_running()
    assert fake.queries["q1"].status_checks == 3     # QUEUED, QUEUED, RUNNING
    assert pending.result().status == "SUCCESS"


def test_measure_async_times_out_if_it_never_starts(ctx, fake):
    fake.async_queued_checks = 5
    pending = ctx.measure_async(SQL)
    with pytest.raises(TimeoutError, match="still QUEUED"):
        pending.wait_until_running(timeout_s=0)
    assert ctx.rows == []                            # not recorded until result()


def test_measure_async_saves_a_failed_query(ctx, fake):
    fake.fail_sql = "BROKEN"
    pending = ctx.measure_async("SELECT HASH_AGG(BROKEN) FROM LINEITEM")
    pending.wait_until_running()                     # it failed before RUNNING; don't time out
    row = pending.result()
    assert row.status == "FAILED_WITH_ERROR" and row.query_id == "q1"
    assert row.error_message == "invalid identifier"
    assert len(fake.runs) == 1


def test_measure_async_rejected_without_an_id_is_a_client_error(ctx, fake):
    fake.fail_sql, fake.failed_query_has_id = "BROKEN", False
    pending = ctx.measure_async("SELECT BROKEN")
    pending.wait_until_running()
    row = pending.result()
    assert row.status == "CLIENT_ERROR" and row.query_id is None
    assert "syntax error" in row.error_message
    assert not any("QUERY_HISTORY" in s for s in fake.statements("control"))


def test_measure_async_refuses_bad_calls_before_submitting(fake, tmp_path):
    ctx = make_context(fake, tmp_path)
    with pytest.raises(RuntimeError, match="only be called from run"):
        ctx.measure_async(SQL)
    ctx.trial = Trial("t", {}, steps=("before", "after"))
    with pytest.raises(RuntimeError, match="use_warehouse"):
        ctx.measure_async(SQL, step="before")
    ctx.use_warehouse(BENCH_WH)
    with pytest.raises(ValueError, match="not one of"):
        ctx.measure_async(SQL)
    assert fake.statements("bench") == [f"USE WAREHOUSE {BENCH_WH}"]
    assert ctx.measure_async(SQL, step="after").result().step == "after"


def test_execute_returns_results_without_saving_anything(ctx, fake):
    res = ctx.execute("SELECT 1")
    assert res.query_id == "q1"
    assert ctx.rows == [] and fake.runs == []


def test_unsafe_names_never_reach_sql(ctx, fake):
    before = len(fake.log)
    with pytest.raises(ValueError):
        ctx.use_warehouse("WH; DROP DATABASE SNOWBENCH")
    with pytest.raises(ValueError):
        ctx.warehouses.ensure("WH-1", "XS")
    with pytest.raises(ValueError):
        ctx.warehouses.ensure("WH", "HUGE")
    assert len(fake.log) == before


def test_scratch_schema_is_created_once_on_control_and_transient(ctx, fake):
    assert not any("SCHEMA" in s for s in fake.statements())    # nothing until it's used
    assert ctx.scratch_schema == "SNOWBENCH.SCRATCH"
    assert ctx.scratch_schema == "SNOWBENCH.SCRATCH"
    created = [e for e in fake.log if "SCHEMA" in e.sql]
    assert [(e.session, e.sql) for e in created] == [
        ("control", "CREATE TRANSIENT SCHEMA IF NOT EXISTS SNOWBENCH.SCRATCH "
                    "DATA_RETENTION_TIME_IN_DAYS = 0")]


def test_scratch_schema_needs_a_configured_ctx(fake, tmp_path):
    ctx = make_context(fake, tmp_path)
    ctx.scratch = None
    with pytest.raises(RuntimeError, match="no scratch schema"):
        ctx.scratch_schema


def test_close_closes_both_sessions(ctx, fake):
    with ctx:
        pass
    assert fake.bench.closed and fake.control.closed


# ---- warehouses ------------------------------------------------------------------------

def test_ensure_creates_then_puts_control_back_on_its_own_warehouse(ctx, fake):
    ctx.warehouses.ensure("SNOWBENCH_WH_NEW", "M")
    created = [s.split()[0:2] for s in fake.statements("control")]
    assert created == [["CREATE", "WAREHOUSE"], ["USE", "WAREHOUSE"], ["ALTER", "WAREHOUSE"]]
    assert fake.current["control"] == CTRL_WH
    assert fake.warehouses["SNOWBENCH_WH_NEW"] == {"state": "SUSPENDED", "size": "MEDIUM", "lag": 0}


def test_ensure_resizes_an_existing_warehouse(ctx, fake):
    ctx.warehouses.ensure(BENCH_WH, "L")
    assert fake.warehouses[BENCH_WH]["size"] == "LARGE"


def test_suspend_waits_until_suspended_and_tolerates_already_suspended(ctx, fake):
    fake.warehouses[BENCH_WH]["state"] = "STARTED"
    fake.suspend_polls = 2
    ctx.warehouses.suspend(BENCH_WH)
    assert sum(s.startswith("SHOW WAREHOUSES") for s in fake.statements("control")) == 3
    ctx.warehouses.suspend(BENCH_WH)                  # already suspended: no error
    assert ctx.warehouses.state(BENCH_WH) == "SUSPENDED"


def test_suspend_times_out(fake, tmp_path):
    ctx = make_context(fake, tmp_path)
    ctx.warehouses.suspend_timeout_s = 0
    fake.warehouses[BENCH_WH]["state"] = "STARTED"
    fake.suspend_polls = 5
    with pytest.raises(TimeoutError, match="SUSPENDING"):
        ctx.warehouses.suspend(BENCH_WH)


def test_suspend_passes_on_other_errors(ctx):
    with pytest.raises(QueryError, match="does not exist"):
        ctx.warehouses.suspend("NO_SUCH_WH")


def test_state_matches_the_exact_name_not_like_wildcards(ctx, fake):
    fake.add_warehouse("SNOWBENCHXWH_TEMPLATE", state="STARTED")   # matches LIKE's "_"
    assert ctx.warehouses.state(BENCH_WH) == "SUSPENDED"
    assert ctx.warehouses.state("NO_SUCH_WH") is None


def test_make_cold_suspends_then_resumes(ctx, fake):
    fake.warehouses[BENCH_WH]["state"] = "STARTED"
    ctx.warehouses.make_cold(BENCH_WH)
    alters = [s for s in fake.statements("control") if s.startswith("ALTER WAREHOUSE")]
    assert alters == [f"ALTER WAREHOUSE {BENCH_WH} SUSPEND",
                      f"ALTER WAREHOUSE {BENCH_WH} RESUME IF SUSPENDED"]
    assert fake.warehouses[BENCH_WH]["state"] == "STARTED"


def test_drop(ctx, fake):
    ctx.warehouses.drop(BENCH_WH)
    assert BENCH_WH not in fake.warehouses


# ---- stores and helpers ----------------------------------------------------------------

def test_runs_insert_names_every_runrow_field(fake):
    store = SnowflakeStore(fake.control, "SNOWBENCH", "RESULTS")
    when = datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc)
    store.save(RunRow("b1", "template", "template:t", 1, execution_ms=Decimal("12.5"),
                      started_at=when, extra={"n": 1}))

    (sql,) = fake.statements("control")
    assert "VALUES" not in sql and sql.endswith("PARSE_JSON(%s)")
    (inserted,) = fake.runs
    assert list(inserted) == [f.name for f in fields(RunRow)]
    assert inserted["execution_ms"] == 12.5 and inserted["started_at"] == when
    assert inserted["extra"] == '{"n": 1}'


def test_jsonl_writes_snowflake_types_as_plain_json(tmp_path):
    when = datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc)
    JsonlStore(tmp_path).save(RunRow("b9", "template", "template:t", 1,
                                     bytes_scanned=Decimal("100"), started_at=when))
    (saved,) = jsonl_rows(tmp_path, "b9")
    assert saved["bytes_scanned"] == 100.0 and saved["started_at"] == when.isoformat()


def test_runrow_update_rejects_unknown_fields():
    with pytest.raises(KeyError, match="no_such_field"):
        RunRow("b", "e", "e:t", 1).update({"no_such_field": 1})


def test_estimate_credits():
    assert estimate_credits("X-Small", 3_600_000) == 1
    assert estimate_credits("Medium", 1800) == 0.002
    assert estimate_credits(None, 1000) is None and estimate_credits("Small", None) is None


def test_pct_scanned_from_cache():
    assert pct_scanned_from_cache(250, 1000, 0.5) == 25.0       # fractions -> percent
    assert pct_scanned_from_cache(25_000, 1000, 50) == 25.0     # already percent
    assert pct_scanned_from_cache(None, 1000, None) is None
    assert pct_scanned_from_cache(0, 0, 0) is None              # nothing scanned

