"""Warehouse commands, all on the control session.

None of these statements needs a running warehouse, so they never warm the bench
warehouse's cache. Experiments reach this through ctx.warehouses.
"""
from __future__ import annotations

import logging
import re
import time

from .executor import Executor, QueryError

log = logging.getLogger(__name__)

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
    def __init__(self, control: Executor, control_warehouse: str,
                 suspend_timeout_s: float = 120):
        self.control = control
        self.control_warehouse = ident(control_warehouse)
        self.suspend_timeout_s = suspend_timeout_s

    def ensure(self, name: str, size: str) -> None:
        """Create the warehouse if it doesn't exist (suspended), then pin its size."""
        n, sz = ident(name), sql_size(size)
        self.control.execute(f"CREATE WAREHOUSE IF NOT EXISTS {n} WITH WAREHOUSE_SIZE = {sz} "
                             "AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE")
        # Snowflake makes a newly created warehouse current for the session that created it.
        # Without this, every metric lookup and result insert afterwards would run on (and
        # warm, and bill) the bench warehouse.
        self.control.execute(f"USE WAREHOUSE {self.control_warehouse}")
        # In case it already existed at another size.
        self.control.execute(f"ALTER WAREHOUSE {n} SET WAREHOUSE_SIZE = {sz}")

    def state(self, name: str) -> str | None:
        """STARTED, SUSPENDED, RESUMING, SUSPENDING..., or None if there's no such warehouse."""
        n = ident(name)
        # LIKE treats _ as a wildcard, so pick the exact name out of the matches.
        for row in self.control.execute(f"SHOW WAREHOUSES LIKE '{n}'").rows:
            row = {k.lower(): v for k, v in row.items()}
            if str(row.get("name", "")).upper() == n:
                return str(row.get("state", "")).upper() or None
        return None

    def suspend(self, name: str) -> None:
        """Suspend and wait until it really is suspended."""
        n = ident(name)
        try:
            self.control.execute(f"ALTER WAREHOUSE {n} SUSPEND")
        except QueryError as exc:
            # "Invalid state. Warehouse 'X' cannot be suspended." means it already is.
            if "cannot be suspended" not in str(exc).lower():
                raise
            log.debug("suspend %s: %s", n, exc)
        deadline = time.monotonic() + self.suspend_timeout_s
        while (state := self.state(n)) != "SUSPENDED":
            if time.monotonic() >= deadline:
                raise TimeoutError(f"warehouse {n} still {state} after {self.suspend_timeout_s}s")
            time.sleep(1)

    def resume(self, name: str) -> None:
        self.control.execute(f"ALTER WAREHOUSE {ident(name)} RESUME IF SUSPENDED")

    def make_cold(self, name: str) -> None:
        """Empty the local cache (suspend), then resume so the next measured query doesn't
        pay start-up time. Snowflake doesn't promise the cache is gone; the next run's
        pct_scanned_from_cache tells you."""
        self.suspend(name)
        self.resume(name)

    def drop(self, name: str) -> None:
        """For warehouses an experiment created just for itself (the template's rules say
        teardown drops them)."""
        self.control.execute(f"DROP WAREHOUSE IF EXISTS {ident(name)}")
