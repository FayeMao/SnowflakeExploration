"""Helpers for the tests marked `snowflake`, which use the real account in .env."""
from __future__ import annotations

from typing import Any

import pytest

from snowbench.config import Settings
from snowbench.executor import Executor, QueryError

# Test batches carry this in BATCHES.NOTES, so they can be found and deleted even when a test
# was interrupted before cleaning up after itself.
PYTEST_NOTE = "pytest --snowflake test batch; deleted by the test"

TABLES = {"EXPERIMENTS", "TRIALS", "BATCHES", "RUNS"}
VIEWS = {"V_RUNS", "V_TRIAL_SUMMARY", "V_CURRENT_BATCH", "V_CURRENT_SUMMARY"}


def rows(session: Executor, sql: str, params: Any = None) -> list[dict]:
    return [{k.upper(): v for k, v in r.items()} for r in session.execute(sql, params).rows]


def one(session: Executor, sql: str, params: Any = None) -> dict:
    (row,) = rows(session, sql, params)
    return row


def require_results_schema(control: Executor, settings: Settings) -> None:
    schema = f"{settings.database}.{settings.schema}"
    try:
        found = ({r["NAME"] for r in rows(control, f"SHOW TABLES IN SCHEMA {schema}")}
                 | {r["NAME"] for r in rows(control, f"SHOW VIEWS IN SCHEMA {schema}")})
    except QueryError as exc:
        pytest.fail(f"can't read {schema} ({exc}); run sql/01_results_schema.sql as SNOWBENCH_ROLE")
    missing = (TABLES | VIEWS) - found
    if missing:
        pytest.fail(f"{schema} is missing {sorted(missing)}; run sql/01_results_schema.sql "
                    "as SNOWBENCH_ROLE")


def delete_test_batches(control: Executor, settings: Settings, experiment_id: str) -> None:
    """Delete the experiment's test batches and their runs. Its EXPERIMENTS and TRIALS rows go
    too, unless a real batch still uses them."""
    schema = f"{settings.database}.{settings.schema}"
    for b in rows(control, f"SELECT BATCH_ID FROM {schema}.BATCHES "
                           "WHERE EXPERIMENT_ID = %s AND NOTES = %s", (experiment_id, PYTEST_NOTE)):
        control.execute(f"DELETE FROM {schema}.RUNS WHERE BATCH_ID = %s", (b["BATCH_ID"],))
        control.execute(f"DELETE FROM {schema}.BATCHES WHERE BATCH_ID = %s", (b["BATCH_ID"],))
    if not rows(control, f"SELECT 1 FROM {schema}.BATCHES WHERE EXPERIMENT_ID = %s LIMIT 1",
                (experiment_id,)):
        for table in ("TRIALS", "EXPERIMENTS"):
            control.execute(f"DELETE FROM {schema}.{table} WHERE EXPERIMENT_ID = %s",
                            (experiment_id,))
