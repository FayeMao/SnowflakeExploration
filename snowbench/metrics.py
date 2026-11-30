"""Turn a query ID into numbers. Every lookup runs on the control session.

Two sources, because neither has everything:
  QUERY_HISTORY_BY_USER     timings, rows, warehouse size, status
  GET_QUERY_OPERATOR_STATS  bytes scanned, partitions scanned/total, % read from cache,
                            bytes spilled

Bytes scanned comes from the table scans' operator stats: history's BYTES_SCANNED counts
whole micro-partitions (on SNOWFLAKE_SAMPLE_DATA, the same number whichever columns a query
reads), while the scans report the column data actually read. History's number is the
fallback when operator stats aren't available.

Check it by hand: measure one query, then compare the numbers with its query profile in
Snowsight.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from .executor import Executor, QueryError

log = logging.getLogger(__name__)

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
    "WAREHOUSE_TYPE": "warehouse_type",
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

# Statuses after which the history row won't change any more.
FINAL_STATUSES = {"SUCCESS", "FAILED_WITH_ERROR", "FAILED_WITH_INCIDENT"}

_HISTORY_SQL = """
SELECT {columns}
FROM TABLE({database}.INFORMATION_SCHEMA.QUERY_HISTORY_BY_USER(RESULT_LIMIT => 1000))
WHERE QUERY_ID = %s
"""

# One row per operator, summed over the query. The aliases in the first five lines are
# RunRow field names; the CACHE_ ones feed pct_scanned_from_cache().
_OPERATOR_SQL = """
SELECT
  SUM(operator_statistics:io:bytes_scanned::NUMBER)                      AS BYTES_SCANNED,
  SUM(operator_statistics:pruning:partitions_scanned::NUMBER)            AS PARTITIONS_SCANNED,
  SUM(operator_statistics:pruning:partitions_total::NUMBER)              AS PARTITIONS_TOTAL,
  SUM(operator_statistics:spilling:bytes_spilled_local_storage::NUMBER)  AS BYTES_SPILLED_LOCAL,
  SUM(operator_statistics:spilling:bytes_spilled_remote_storage::NUMBER) AS BYTES_SPILLED_REMOTE,
  SUM(operator_statistics:io:bytes_scanned::NUMBER
      * operator_statistics:io:percentage_scanned_from_cache::FLOAT)      AS CACHE_WEIGHTED,
  SUM(IFF(operator_statistics:io:percentage_scanned_from_cache IS NULL, NULL,
          operator_statistics:io:bytes_scanned::NUMBER))                 AS CACHE_BYTES,
  MAX(operator_statistics:io:percentage_scanned_from_cache::FLOAT)       AS CACHE_MAX
FROM TABLE(GET_QUERY_OPERATOR_STATS(%s))
"""
# Applied after the history fields, so BYTES_SCANNED here replaces history's.
_OPERATOR_FIELDS = ("BYTES_SCANNED", "PARTITIONS_SCANNED", "PARTITIONS_TOTAL",
                    "BYTES_SPILLED_LOCAL", "BYTES_SPILLED_REMOTE")


def estimate_credits(warehouse_size: str | None, execution_ms: float | None) -> float | None:
    """Size rate x execution time: what the query cost, not what was billed (billing has a
    60-second minimum per resume and counts idle time)."""
    rate = CREDITS_PER_HOUR.get(str(warehouse_size or "").upper())
    if rate is None or execution_ms is None:
        return None
    return round(rate * float(execution_ms) / 3_600_000, 8)


def pct_scanned_from_cache(weighted: Any, scanned_bytes: Any, largest: Any) -> float | None:
    """Percent (0-100) of the bytes table scans read from the warehouse's local cache.

    Snowflake reports each scan's share as a 0-1 fraction, so the byte-weighted average is
    scaled by 100. If a value above 1 ever shows up, it's taken to be a percent already."""
    if weighted is None or not scanned_bytes:
        return None
    avg = float(weighted) / float(scanned_bytes)
    return round(avg if largest is not None and float(largest) > 1 else avg * 100, 3)


class Metrics:
    def __init__(self, control: Executor, database: str, timeout_s: float = 90):
        self.control = control
        self.database = database
        self.timeout_s = timeout_s

    def collect(self, query_id: str) -> dict[str, Any]:
        """RunRow field values for a finished query. Anything not found is left out."""
        hist, ops = self._history(query_id), self._operator_stats(query_id)
        out = {f: hist[c] for c, f in HISTORY_FIELDS.items() if hist.get(c) is not None}
        out |= {c.lower(): ops[c] for c in _OPERATOR_FIELDS if ops.get(c) is not None}
        pct = pct_scanned_from_cache(ops.get("CACHE_WEIGHTED"), ops.get("CACHE_BYTES"),
                                     ops.get("CACHE_MAX"))
        if pct is not None:
            out["pct_scanned_from_cache"] = pct
        credits = estimate_credits(out.get("warehouse_size"), out.get("execution_ms"))
        if credits is not None:
            out["estimated_credits"] = credits
        return out

    def _history(self, query_id: str) -> dict[str, Any]:
        """The query's history row, once its status is final.

        The row can lag behind the query finishing, so poll: 0.5 s, doubling up to 5 s.
        After timeout_s, return whatever there is: a row with missing metrics beats losing
        the run."""
        sql = _HISTORY_SQL.format(columns=", ".join(HISTORY_FIELDS), database=self.database)
        deadline = time.monotonic() + self.timeout_s
        delay = 0.5
        while True:
            rows = self.control.execute(sql, (query_id,)).rows
            row = rows[0] if rows else {}
            if str(row.get("EXECUTION_STATUS", "")).upper() in FINAL_STATUSES:
                return row
            if time.monotonic() >= deadline:
                log.warning("query history for %s not final after %ss (status %s)",
                            query_id, self.timeout_s, row.get("EXECUTION_STATUS"))
                return row
            time.sleep(delay)
            delay = min(delay * 2, 5)

    def _operator_stats(self, query_id: str) -> dict[str, Any]:
        try:
            rows = self.control.execute(_OPERATOR_SQL, (query_id,)).rows
        except QueryError as exc:   # usually the role lacks MONITOR on the bench warehouse
            log.warning("GET_QUERY_OPERATOR_STATS failed for %s: %s", query_id, exc)
            return {}
        return rows[0] if rows else {}
