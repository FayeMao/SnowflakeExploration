
"""Claim: Snowflake warehouses cache data from the storage layer.

Design: Execute the same aggregate query repeatedly on the same warehouse.
Compare the first execution against subsequent executions to measure the
effect of warehouse caching. Keep the table, query and warehouse size fixed.

Trials: cold_warm. Steps per run: cold, warm.
The runner must disable result reuse and clear the warehouse cache before
each run, but not between the cold and warm measurements.
"""
from __future__ import annotations

from typing import Any

from ..experiment import Experiment, Trial

SCALES = ("TPCH_SF1", "TPCH_SF10", "TPCH_SF100", "TPCH_SF1000")
WAREHOUSE_SIZES = ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL")


class CachingExperiment(Experiment):
    id = "caching"
    name = "Warehouse caching"
    claim = "Warehouses cache data from the storage layer."
    hypothesis = "Warm-cache queries should execute faster than cold-cache queries."

    cold_each_run = True
    result_cache = False
    default_params = {"scale": "TPCH_SF1", "warehouse_size": "XS"}

    def trials(self) -> list[Trial]:
        scale = self.params["scale"]
        size = self.params["warehouse_size"]

        if scale not in SCALES:
            raise ValueError(f"scale must be one of {SCALES}, not {scale!r}")
        if size not in WAREHOUSE_SIZES:
            raise ValueError(
                f"warehouse_size must be one of {WAREHOUSE_SIZES}, not {size!r}"
            )

        table = f"SNOWFLAKE_SAMPLE_DATA.{scale}.LINEITEM"

        return [
            Trial(
                label="cold_warm",
                config={"table": table, "warehouse_size": size},
                description="Compare cold-cache and warm-cache query performance",
                steps=("cold", "warm"),
            )
        ]

    def setup(self, ctx: Any) -> None:
        self.trials()
        warehouse = self.warehouse_for(None)
        ctx.warehouses.ensure(warehouse, self.params["warehouse_size"])
        ctx.use_warehouse(warehouse)

    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        query = (
            f"SELECT HASH_AGG(L_ORDERKEY, L_PARTKEY, L_EXTENDEDPRICE) "
            f"FROM {trial.config['table']}"
        )

        ctx.measure(query, step="cold")
        ctx.measure(query, step="warm")

    def teardown(self, ctx: Any) -> None:
        ctx.warehouses.suspend(self.warehouse_for(None))
