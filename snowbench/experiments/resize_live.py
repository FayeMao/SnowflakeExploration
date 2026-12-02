"""Claim: A running warehouse can be resized on the fly, without disrupting the queries
already running on it.

Design: Each run starts the bench warehouse cold at the trial's starting size. It starts
a long scan without waiting for it (in_flight). Once that scan is running, it resizes the
warehouse with ALTER WAREHOUSE ... WAIT_FOR_COMPLETION = TRUE (resize). After the scan
finishes, a second query runs on the new size (after_resize). Two resize trials go up
(XS -> M) and down (M -> XS). Two steady trials run the same two queries at XS and at M
with no resize, as baselines. The in-flight query reads LINEITEM and the after query reads
ORDERS, so the after query never gets a cache head start from the in-flight one.

"Without disruption" means: in_flight succeeds in every resize trial, and its time matches
the steady trial at the starting size (queries already running keep their compute).
after_resize matches the steady trial at the new size (new queries get the new compute).

Trials: up_xs_to_m, down_m_to_xs, steady_xs, steady_m.
Steps per run: in_flight, resize, after_resize (steady trials: in_flight, after_resize).
"""
from __future__ import annotations

import time
from typing import Any

from ..experiment import Experiment, Trial

# Params end up in SQL text, so only accept known values.
SCALES = ("TPCH_SF1", "TPCH_SF10", "TPCH_SF100", "TPCH_SF1000")
SIZES = ("XS", "S", "M", "L", "XL")
# ALTER WAREHOUSE takes Snowflake's size names, not ctx's short ones.
SNOWFLAKE_SIZES = {"XS": "XSMALL", "S": "SMALL", "M": "MEDIUM", "L": "LARGE", "XL": "XLARGE"}

RESIZE_STEPS = ("in_flight", "resize", "after_resize")
# Steady trials keep the same step names so their lines sit next to the resize trials'
# on the dashboard. Nothing is resized between them.
STEADY_STEPS = ("in_flight", "after_resize")

IN_FLIGHT_TABLE = "LINEITEM"
AFTER_TABLE = "ORDERS"


class ResizeLiveExperiment(Experiment):
    id = "resize_live"
    name = "Live warehouse resize"
    claim = "Compute resizes on the fly without disruption."
    hypothesis = ("A query already running when the warehouse is resized finishes "
                  "successfully, in about the same time as with no resize at its starting "
                  "size. The next query runs at the new size's speed. The resize itself "
                  "takes seconds, not minutes.")

    # run() makes the warehouse cold itself, because each trial starts at its own size.
    # The runner's make_cold() would resume it at whatever size the previous trial left.
    cold_each_run = False

    default_params = {
        "scale": "TPCH_SF10",
        "small_size": "XS",
        "large_size": "M",
        # Seconds to wait after in_flight starts running before resizing, so the
        # resize lands mid-scan rather than during compilation.
        "resize_delay_s": 2,
    }

    def trials(self) -> list[Trial]:
        scale = self.params["scale"]
        if scale not in SCALES:
            raise ValueError(f"scale must be one of {SCALES}, not {scale!r}")
        small, large = self.params["small_size"], self.params["large_size"]
        for size in (small, large):
            if size not in SIZES:
                raise ValueError(f"sizes must be one of {SIZES}, not {size!r}")
        if SIZES.index(small) >= SIZES.index(large):
            raise ValueError(f"small_size ({small}) must be smaller than large_size ({large})")

        s, l = small.lower(), large.lower()
        common = {"scale": scale}
        return [
            Trial(
                label=f"up_{s}_to_{l}",
                config={**common, "from_size": small, "to_size": large},
                description=f"Resize {small} -> {large} while a scan is running",
                steps=RESIZE_STEPS,
            ),
            Trial(
                label=f"down_{l}_to_{s}",
                config={**common, "from_size": large, "to_size": small},
                description=f"Resize {large} -> {small} while a scan is running",
                steps=RESIZE_STEPS,
            ),
            Trial(
                label=f"steady_{s}",
                config={**common, "from_size": small, "to_size": None},
                description=f"Same queries at {small}, no resize (baseline)",
                steps=STEADY_STEPS,
            ),
            Trial(
                label=f"steady_{l}",
                config={**common, "from_size": large, "to_size": None},
                description=f"Same queries at {large}, no resize (baseline)",
                steps=STEADY_STEPS,
            ),
        ]

    def setup(self, ctx: Any) -> None:
        wh = self.warehouse_for(None)
        ctx.warehouses.ensure(wh, self.params["small_size"])
        ctx.use_warehouse(wh)

    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        wh = self.warehouse_for(None)
        cfg = trial.config
        target = cfg["to_size"]
        extra = {"from_size": cfg["from_size"], "to_size": target}

        self._start_cold(ctx, wh, cfg["from_size"])

        # Submitted without waiting, so the resize below can land while this scan is running.
        pending = ctx.measure_async(self._sql(cfg, IN_FLIGHT_TABLE), step="in_flight", extra=extra)
        pending.wait_until_running()
        time.sleep(self.params["resize_delay_s"])

        resize = None
        if target is not None:
            # Measured on the bench session while in_flight is still running there.
            # WAIT_FOR_COMPLETION makes the ALTER return only once the new compute is
            # provisioned, so its execution_ms is the resize time.
            resize = ctx.measure(
                f"ALTER WAREHOUSE {wh} SET WAREHOUSE_SIZE = {SNOWFLAKE_SIZES[target]} "
                f"WAIT_FOR_COMPLETION = TRUE",
                step="resize",
                extra=extra,
            )

        in_flight = pending.result()

        ctx.measure(
            self._sql(cfg, AFTER_TABLE),
            step="after_resize",
            extra={
                **extra,
                "in_flight_status": in_flight.status,
                "resize_status": resize.status if resize else None,
                # True when the resize finished while in_flight was still running: the
                # strongest test of the claim. False means the scan ended first, so
                # raise the scale or lower resize_delay_s.
                "resize_done_mid_query": _resize_done_mid_query(in_flight, resize),
            },
        )

    def teardown(self, ctx: Any) -> None:
        wh = self.warehouse_for(None)
        ctx.warehouses.suspend(wh)
        # Leave it at the small size so the next batch starts the same way. Resizing a
        # suspended warehouse doesn't start it.
        ctx.warehouses.ensure(wh, self.params["small_size"])

    # -- helpers -----------------------------------------------------------------------

    def _sql(self, cfg: dict, table: str) -> str:
        return f"SELECT HASH_AGG(*) FROM SNOWFLAKE_SAMPLE_DATA.{cfg['scale']}.{table}"

    def _start_cold(self, ctx: Any, wh: str, size: str) -> None:
        # Suspend to drop the local cache, set the size while suspended (instant), then
        # resume and wait. That keeps start-up time out of in_flight.
        ctx.warehouses.suspend(wh)
        ctx.warehouses.ensure(wh, size)
        ctx.warehouses.resume(wh)
        deadline = time.monotonic() + 120
        while ctx.warehouses.state(wh) != "STARTED":
            if time.monotonic() > deadline:
                raise TimeoutError(f"warehouse {wh} not STARTED after 120s")
            time.sleep(1)


def _resize_done_mid_query(in_flight: Any, resize: Any) -> bool | None:
    if resize is None or in_flight.ended_at is None or resize.ended_at is None:
        return None
    return resize.ended_at <= in_flight.ended_at