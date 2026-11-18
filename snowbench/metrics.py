"""Step 2: turn a query ID into numbers. Every lookup runs on the control session.

Two sources, because neither has everything:
  QUERY_HISTORY_BY_USER     timings, bytes scanned, rows, warehouse size, status
  GET_QUERY_OPERATOR_STATS  partitions scanned/total, % read from cache, bytes spilled

Check step 2 by hand: measure one query, then compare the numbers with its query profile
in Snowsight.
"""
from __future__ import annotations

from typing import Any

from .executor import Executor

# Standard warehouses. Keys are the spellings query history reports.
CREDITS_PER_HOUR = {
    "X-SMALL": 1, "SMALL": 2, "MEDIUM": 4, "LARGE": 8, "X-LARGE": 16,
    "2X-LARGE": 32, "3X-LARGE": 64, "4X-LARGE": 128,
}

# query history column -> RunRow field
HISTORY_FIELDS = {
    "EXECUTION_STATUS": "status",
    "ERROR_MESSAGE": "error_message",
    "WAREHOUSE_NAME": "warehouse_name",
    "WAREHOUSE_SIZE": "warehouse_size",
    "START_TIME": "started_at",
    "END_TIME": "ended_at",
    "TOTAL_ELAPSED_TIME": "total_elapsed_ms",
    "COMPILATION_TIME": "compilation_ms",
    "EXECUTION_TIME": "execution_ms",
    "QUEUED_PROVISIONING_TIME": "queued_provisioning_ms",
    "QUEUED_OVERLOAD_TIME": "queued_overload_ms",
    "BYTES_SCANNED": "bytes_scanned",
    "ROWS_PRODUCED": "rows_produced",
}

# operator stats column (as your SQL aliases them) -> RunRow field
OPERATOR_FIELDS = {
    "PARTITIONS_SCANNED": "partitions_scanned",
    "PARTITIONS_TOTAL": "partitions_total",
    "PCT_SCANNED_FROM_CACHE": "pct_scanned_from_cache",
    "BYTES_SPILLED_LOCAL": "bytes_spilled_local",
    "BYTES_SPILLED_REMOTE": "bytes_spilled_remote",
}


def estimate_credits(warehouse_size: str | None, execution_ms: float | None) -> float | None:
    """Size rate x execution time: what the query cost, not what was billed (billing has a
    60-second minimum per resume and counts idle time)."""
    rate = CREDITS_PER_HOUR.get(str(warehouse_size or "").upper())
    if rate is None or execution_ms is None:
        return None
    return round(rate * float(execution_ms) / 3_600_000, 8)


class Metrics:
    def __init__(self, control: Executor, database: str, timeout_s: float = 90):
        self.control = control
        self.database = database
        self.timeout_s = timeout_s

    def collect(self, query_id: str) -> dict[str, Any]:
        """RunRow field values for a finished query. Anything not found is left out."""
        hist, ops = self._history(query_id), self._operator_stats(query_id)
        out = {f: hist[c] for c, f in HISTORY_FIELDS.items() if hist.get(c) is not None}
        out |= {f: ops[c] for c, f in OPERATOR_FIELDS.items() if ops.get(c) is not None}
        credits = estimate_credits(out.get("warehouse_size"), out.get("execution_ms"))
        if credits is not None:
            out["estimated_credits"] = credits
        return out

    def _history(self, query_id: str) -> dict[str, Any]:
        # TODO(step 2):
        #   - SELECT the HISTORY_FIELDS columns
        #     FROM TABLE(<database>.INFORMATION_SCHEMA.QUERY_HISTORY_BY_USER(RESULT_LIMIT => 1000))
        #     WHERE QUERY_ID = %s
        #   - the row can lag behind the query finishing: poll until EXECUTION_STATUS is
        #     final (SUCCESS, FAILED_WITH_ERROR, FAILED_WITH_INCIDENT), sleeping 0.5 s and
        #     doubling up to 5 s
        #   - after self.timeout_s, log a warning and return whatever you have ({} if
        #     nothing): a row with missing metrics beats losing the run
        raise NotImplementedError("step 2: Metrics._history")

    def _operator_stats(self, query_id: str) -> dict[str, Any]:
        # TODO(step 2):
        #   - SELECT ... FROM TABLE(GET_QUERY_OPERATOR_STATS(%s)), one row per operator.
        #     Sum operator_statistics:pruning:partitions_scanned / partitions_total and
        #     operator_statistics:spilling:bytes_spilled_local_storage / _remote_storage
        #   - % from cache: operator_statistics:io:percentage_scanned_from_cache is a 0-1
        #     fraction per scan; weight it by io:bytes_scanned, then x100
        #   - alias the results to the OPERATOR_FIELDS names
        #   - it fails without MONITOR on the warehouse: log it and return {}
        raise NotImplementedError("step 2: Metrics._operator_stats")
