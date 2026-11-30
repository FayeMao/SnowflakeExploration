"""ctx against the real Snowflake account in .env: the SQL the fake can't check.

  pytest --snowflake tests/test_snowflake.py

Skipped without --snowflake. Uses a few minutes of XS warehouses (well under 0.1 credits):
it creates SNOWBENCH_WH_CTX_TEST and SNOWBENCH_WH_CTX_LIFECYCLE and drops both at the end.
"""
from __future__ import annotations

import json

import pytest

from snowbench.context import open_context
from snowbench.executor import QueryError
from snowbench.experiment import Experiment, Trial
from snowbench.results import SnowflakeStore

from .online import require_results_schema

pytestmark = pytest.mark.snowflake

TEST_WH = "SNOWBENCH_WH_CTX_TEST"
LIFECYCLE_WH = "SNOWBENCH_WH_CTX_LIFECYCLE"
LINEITEM = "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM"
QUERY = f"SELECT HASH_AGG(L_ORDERKEY) FROM {LINEITEM}"


class CtxCheck(Experiment):
    id = "ctx_check"

    def trials(self):
        return [Trial("probe", {})]

    def run(self, ctx, trial, run_number):
        pass


@pytest.fixture(scope="module")
def ctx(settings, tmp_path_factory):
    exp = CtxCheck()
    with open_context(exp, to_snowflake=False, settings=settings,
                      results_dir=tmp_path_factory.mktemp("results")) as c:
        c.warehouses.ensure(TEST_WH, "XS")
        try:
            c.use_warehouse(TEST_WH)
            c.trial, c.run_number = exp.trials()[0], 1
            yield c
        finally:
            c.warehouses.drop(TEST_WH)


def one(result) -> dict:
    (row,) = result.rows
    return {k.upper(): v for k, v in row.items()}


def current_warehouse(session) -> str:
    return one(session.execute("SELECT CURRENT_WAREHOUSE() AS WH"))["WH"]


def test_sessions_are_set_up(ctx, settings):
    assert one(ctx.control.execute("SELECT CURRENT_ROLE() AS R"))["R"] == settings.role.upper()
    # ensure() created TEST_WH from the control session; it must have switched back.
    assert current_warehouse(ctx.control) == settings.control_warehouse.upper()
    assert current_warehouse(ctx.bench) == TEST_WH
    params = [{k.lower(): v for k, v in r.items()} for r in
              ctx.execute("SHOW PARAMETERS LIKE 'USE_CACHED_RESULT' IN SESSION").rows]
    assert params[0]["value"].lower() == "false"


def test_measure_collects_every_metric(ctx):
    row = ctx.measure(QUERY, extra={"probe": True})

    assert row.status == "SUCCESS", row.error_message
    assert row.query_id and row.warehouse_name == TEST_WH
    assert row.warehouse_size == "X-Small" and row.warehouse_type == "STANDARD"
    for name in ("execution_ms", "total_elapsed_ms", "compilation_ms", "bytes_scanned",
                 "partitions_scanned", "partitions_total", "estimated_credits", "client_wall_ms"):
        value = getattr(row, name)
        assert value is not None and value > 0, f"{name} = {value!r}"
    assert row.rows_produced == 1
    assert row.started_at is not None and row.ended_at is not None
    assert row.queued_provisioning_ms is not None and row.queued_overload_ms is not None
    assert row.pct_scanned_from_cache is not None and 0 <= row.pct_scanned_from_cache <= 100


def test_warm_rerun_uses_the_warehouse_cache_not_the_result_cache(ctx):
    ctx.measure(QUERY)
    warm = ctx.measure(QUERY)
    assert warm.bytes_scanned, "answered from the result cache: USE_CACHED_RESULT isn't off"
    assert warm.pct_scanned_from_cache > 1, (
        f"warm cache read {warm.pct_scanned_from_cache}%: should be a 0-100 percent, "
        "not a 0-1 fraction")


def test_bytes_scanned_counts_only_the_columns_read(ctx):
    # Query history reports the same bytes whichever columns are read; the scans don't.
    one = ctx.measure(f"SELECT HASH_AGG(L_ORDERKEY) FROM {LINEITEM}")
    every = ctx.measure(f"SELECT HASH_AGG(*) FROM {LINEITEM}")
    assert 0 < one.bytes_scanned < every.bytes_scanned / 4, (one.bytes_scanned, every.bytes_scanned)


def test_query_tag_is_in_query_history(ctx, settings):
    row = ctx.measure(QUERY)
    hist = one(ctx.control.execute(
        f"SELECT QUERY_TAG FROM TABLE({settings.database}.INFORMATION_SCHEMA."
        "QUERY_HISTORY_BY_USER(RESULT_LIMIT => 1000)) WHERE QUERY_ID = %s", (row.query_id,)))
    assert json.loads(hist["QUERY_TAG"]) == {
        "app": "snowbench", "batch": ctx.batch_id, "exp": "ctx_check", "trial": "probe",
        "run": 1, "step": "main"}


def test_failed_query_becomes_a_failed_row(ctx):
    row = ctx.measure(f"SELECT NO_SUCH_COLUMN FROM {LINEITEM}")
    assert row.status == "FAILED_WITH_ERROR" and row.query_id
    assert "invalid identifier" in row.error_message.lower()


def test_execute_returns_rows_and_raises_on_errors(ctx):
    res = ctx.execute("SELECT 1 AS ONE, 'x' AS TWO")
    assert res.query_id and res.rows == [{"ONE": 1, "TWO": "x"}]
    with pytest.raises(QueryError, match="invalid identifier") as info:
        ctx.execute(f"SELECT NO_SUCH_COLUMN FROM {LINEITEM}")
    assert info.value.query_id


def test_experiments_can_build_tables_in_the_scratch_schema(ctx, settings):
    schema = ctx.scratch_schema
    assert schema == f"{settings.database}.SCRATCH"
    table = f"{schema}.CTX_CHECK_SCRATCH"
    try:
        ctx.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT 1 AS X")   # bench session
        assert one(ctx.execute(f"SELECT COUNT(*) AS N FROM {table}"))["N"] == 1
        (found,) = [{k.lower(): v for k, v in r.items()} for r in
                    ctx.control.execute(f"SHOW TABLES LIKE 'CTX_CHECK_SCRATCH' IN SCHEMA {schema}").rows]
        assert found["kind"] == "TRANSIENT" and str(found["retention_time"]) == "0"
    finally:
        ctx.execute(f"DROP TABLE IF EXISTS {table}")
    assert not ctx.control.execute(f"SHOW TABLES LIKE 'CTX_CHECK_SCRATCH' IN SCHEMA {schema}").rows


def test_warehouse_lifecycle(ctx, settings):
    wh = ctx.warehouses

    def size():
        rows = [{k.lower(): v for k, v in r.items()} for r in
                ctx.control.execute(f"SHOW WAREHOUSES LIKE '{LIFECYCLE_WH}'").rows]
        return [r["size"] for r in rows if r["name"] == LIFECYCLE_WH][0]

    wh.drop(LIFECYCLE_WH)                          # left over from an interrupted run
    try:
        wh.ensure(LIFECYCLE_WH, "S")
        assert current_warehouse(ctx.control) == settings.control_warehouse.upper()
        assert wh.state(LIFECYCLE_WH) == "SUSPENDED" and size() == "Small"
        wh.ensure(LIFECYCLE_WH, "XS")              # already exists: only the size changes
        assert size() == "X-Small"
        wh.suspend(LIFECYCLE_WH)                   # already suspended: no error
        wh.make_cold(LIFECYCLE_WH)
        assert wh.state(LIFECYCLE_WH) in ("STARTED", "RESUMING")
        wh.suspend(LIFECYCLE_WH)
        assert wh.state(LIFECYCLE_WH) == "SUSPENDED"
    finally:
        wh.drop(LIFECYCLE_WH)
    assert wh.state(LIFECYCLE_WH) is None


def test_rows_insert_into_the_runs_table(ctx, settings):
    require_results_schema(ctx.control, settings)
    row = ctx.measure(QUERY, extra={"probe": "insert"})
    store = SnowflakeStore(ctx.control, settings.database, settings.schema)
    try:
        store.save(row)
        saved = one(ctx.control.execute(
            f"SELECT EXECUTION_MS, BYTES_SCANNED, STARTED_AT, EXTRA FROM {store.table} "
            "WHERE RUN_ID = %s", (row.run_id,)))
    finally:
        ctx.control.execute(f"DELETE FROM {store.table} WHERE RUN_ID = %s", (row.run_id,))
    assert float(saved["EXECUTION_MS"]) == float(row.execution_ms)
    assert int(saved["BYTES_SCANNED"]) == int(row.bytes_scanned)
    assert abs((saved["STARTED_AT"] - row.started_at).total_seconds()) < 0.001
    assert json.loads(saved["EXTRA"]) == {"probe": "insert"}
