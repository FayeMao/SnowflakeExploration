"""
Rosaline Scully

November 26, 2026

Claim: Snowflake uses linear scaling. Each compute instance introduced will
2x throughput for 2x the price.

Design: Compare one TPC-H Q1-style query across warehouse sizes.

Trials: The runner must honor cold_each_run and result_cache, resolve warehouse_for(trial)
for every trial, and collect execution time and scan/cache metrics. Credit rates
are an explicit Gen1 model, not measured billing or a claim about account rates.
"""
from __future__ import annotations

from typing import Any

from ..experiment import Experiment, Trial

SCALES = ("TPCH_SF1", "TPCH_SF10", "TPCH_SF100", "TPCH_SF1000")
SIZES = ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL")


def query_for(schema: str) -> str:
    """Q1-style pricing summary; fixed date, small grouped result, no wildcard."""
    return f"""SELECT
    L_RETURNFLAG, L_LINESTATUS,
    SUM(L_QUANTITY) AS SUM_QTY,
    SUM(L_EXTENDEDPRICE) AS SUM_BASE_PRICE,
    SUM(L_EXTENDEDPRICE * (1 - L_DISCOUNT)) AS SUM_DISC_PRICE,
    SUM(L_EXTENDEDPRICE * (1 - L_DISCOUNT) * (1 + L_TAX)) AS SUM_CHARGE,
    AVG(L_QUANTITY) AS AVG_QTY,
    AVG(L_EXTENDEDPRICE) AS AVG_PRICE,
    AVG(L_DISCOUNT) AS AVG_DISC,
    COUNT(*) AS COUNT_ORDER
FROM SNOWFLAKE_SAMPLE_DATA.{schema}.LINEITEM
WHERE L_SHIPDATE <= DATE '1998-09-02'
GROUP BY L_RETURNFLAG, L_LINESTATUS
ORDER BY L_RETURNFLAG, L_LINESTATUS"""


class ScalingTPCHExperiment(Experiment):
    id = "scaling_tpch"
    name = "Warehouse scaling on TPC-H data"
    claim = "Each size step doubles speed for the same credits."
    hypothesis = (
        "Adjacent sizes approximately halve execution time while execution-time "
        "credit estimates remain approximately constant."
    )
    cold_each_run = True
    result_cache = False
    default_params = {
        "scale": "TPCH_SF1",
        "warehouse_sizes": ("XS", "S", "M"),
        "credits_per_hour": (1.0, 2.0, 4.0),
    }

    def trials(self) -> list[Trial]:
        scale = self.params["scale"]
        sizes = self.params["warehouse_sizes"]
        rates = self.params["credits_per_hour"]
        if scale not in SCALES:
            raise ValueError(f"scale must be one of {SCALES}")
        if not isinstance(sizes, (list, tuple)) or len(sizes) < 2:
            raise ValueError("warehouse_sizes must contain at least two adjacent sizes")
        if any(size not in SIZES for size in sizes):
            raise ValueError(f"warehouse_sizes must use {SIZES}")
        positions = [SIZES.index(size) for size in sizes]
        if any(right != left + 1 for left, right in zip(positions, positions[1:])):
            raise ValueError("warehouse_sizes must be unique, ascending and adjacent")
        if not isinstance(rates, (list, tuple)) or len(rates) != len(sizes):
            raise ValueError("provide one credits_per_hour value per warehouse size")
        from math import isfinite
        if any(type(rate) not in (int, float) or not isfinite(rate) or rate <= 0
               for rate in rates):
            raise ValueError("credit rates must be finite positive numbers")
        return [
            Trial(
                label=size.lower(),
                config={"scale": scale, "warehouse_size": size,
                        "credits_per_hour": float(rate), "query_id": "q1_style"},
                description=f"Same Q1-style query on {size}",
            )
            for size, rate in zip(sizes, rates)
        ]

    def warehouse_for(self, trial: Trial | None) -> str:
        if trial is None:
            raise ValueError("scaling_tpch requires a trial to choose its warehouse")
        return f"SNOWBENCH_WH_SCALING_TPCH_{trial.config['warehouse_size']}"

    def setup(self, ctx: Any) -> None:
        for trial in self.trials():
            warehouse = self.warehouse_for(trial)
            ctx.warehouses.ensure(warehouse, trial.config["warehouse_size"])
            # Do not leave larger warehouses idle while other trials run.
            ctx.warehouses.suspend(warehouse)

    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        ctx.use_warehouse(self.warehouse_for(trial))
        try:
            ctx.measure(
                query_for(trial.config["scale"]),
                step="main",
                extra={"warehouse_size": trial.config["warehouse_size"],
                       "credits_per_hour": trial.config["credits_per_hour"],
                       "credit_model": "execution_time_estimate", "query_id": "q1_style"},
            )
        finally:
            ctx.warehouses.suspend(self.warehouse_for(trial))

    def teardown(self, ctx: Any) -> None:
        # Attempt every cleanup even if an earlier suspension fails.
        first_error = None
        for trial in self.trials():
            try:
                ctx.warehouses.suspend(self.warehouse_for(trial))
            except Exception as error:
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error
