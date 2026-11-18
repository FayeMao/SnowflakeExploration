"""Step 5: warehouse commands, all on the control session.

None of these statements needs a running warehouse, so they never warm the bench
warehouse's cache. Experiments reach this through ctx.warehouses.
"""
from __future__ import annotations

import re

from .executor import Executor

# Sizes experiments may ask for -> the keyword CREATE/ALTER WAREHOUSE takes.
SIZES = {"XS": "XSMALL", "S": "SMALL", "M": "MEDIUM", "L": "LARGE", "XL": "XLARGE"}

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def ident(name: str) -> str:
    """Check an unquoted identifier before it's pasted into SQL text."""
    if not isinstance(name, str) or not _IDENT.match(name):
        raise ValueError(f"unsafe identifier: {name!r}")
    return name.upper()


def sql_size(size: str) -> str:
    try:
        return SIZES[str(size).strip().upper()]
    except KeyError:
        raise ValueError(f"unknown warehouse size {size!r}; use one of {list(SIZES)}") from None


class Warehouses:
    def __init__(self, control: Executor, control_warehouse: str):
        self.control = control
        self.control_warehouse = ident(control_warehouse)

    def ensure(self, name: str, size: str) -> None:
        """Create the warehouse if it doesn't exist (suspended), then pin its size."""
        # TODO(step 5):
        #   - CREATE WAREHOUSE IF NOT EXISTS <name> WITH WAREHOUSE_SIZE = <sql_size(size)>
        #       AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE
        #   - then USE WAREHOUSE <self.control_warehouse>: Snowflake makes a newly created
        #     warehouse current for the session that created it, so without this every
        #     metric lookup afterwards would run on (and warm, and bill) the bench warehouse
        #   - then ALTER WAREHOUSE <name> SET WAREHOUSE_SIZE = ..., in case it already
        #     existed at another size
        raise NotImplementedError("step 5: Warehouses.ensure")

    def suspend(self, name: str) -> None:
        """Suspend and wait until it really is suspended."""
        # TODO(step 5):
        #   - ALTER WAREHOUSE <name> SUSPEND. It errors if the warehouse is already
        #     suspended; treat that error as success
        #   - suspending isn't instant: poll SHOW WAREHOUSES LIKE '<name>' until state is
        #     SUSPENDED (LIKE treats _ as a wildcard, so match the exact name in the rows)
        raise NotImplementedError("step 5: Warehouses.suspend")

    def resume(self, name: str) -> None:
        # TODO(step 5): ALTER WAREHOUSE <name> RESUME IF SUSPENDED
        raise NotImplementedError("step 5: Warehouses.resume")

    def make_cold(self, name: str) -> None:
        """Empty the local cache (suspend), then resume so the next measured query doesn't
        pay start-up time. Snowflake doesn't promise the cache is gone; the next run's
        pct_scanned_from_cache tells you."""
        self.suspend(name)
        self.resume(name)
