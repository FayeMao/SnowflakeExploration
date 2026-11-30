"""Claim: Snowflake stores data in a columnar format.

Design: aggregate explicit, nested subsets of 1, 2, 4, 8 and 16 LINEITEM
columns, keeping the table, rows and warehouse size fixed. Compare bytes scanned;
execution time is secondary because hashing more columns also adds CPU work.

Trials: 01_cols, 02_cols, 04_cols, 08_cols, 16_cols. Steps per run: main.
The runner must disable result reuse and reset the warehouse cache before each
run, using the flags below. No Snowflake connection is opened by this module.
"""
from __future__ import annotations

from typing import Any

from ..experiment import Experiment, Trial

SCALES = ("TPCH_SF1", "TPCH_SF10", "TPCH_SF100", "TPCH_SF1000")
WAREHOUSE_SIZES = ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL")
COLUMNS = (
    "L_ORDERKEY", "L_PARTKEY", "L_SUPPKEY", "L_LINENUMBER",
    "L_QUANTITY", "L_EXTENDEDPRICE", "L_DISCOUNT", "L_TAX",
    "L_RETURNFLAG", "L_LINESTATUS", "L_SHIPDATE", "L_COMMITDATE",
    "L_RECEIPTDATE", "L_SHIPINSTRUCT", "L_SHIPMODE", "L_COMMENT",
)


class ColumnarExperiment(Experiment):
    id = "columnar"
    name = "Columnar storage"
    claim = "Data is stored in a columnar format."
    hypothesis = "Bytes scanned generally increases as more columns are read."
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
                label=f"{count:02d}_cols",
                config={
                    "table": table,
                    "columns": list(COLUMNS[:count]),
                    "column_count": count,
                    "warehouse_size": size,
                },
                description=f"HASH_AGG over {count} explicit LINEITEM columns",
            )
            for count in (1, 2, 4, 8, 16)
        ]

    def setup(self, ctx: Any) -> None:
        # Validate before creating or resizing any warehouse, even if the runner
        # calls setup before trials.
        self.trials()
        warehouse = self.warehouse_for(None)
        ctx.warehouses.ensure(warehouse, self.params["warehouse_size"])
        ctx.use_warehouse(warehouse)

    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        columns = ", ".join(trial.config["columns"])
        # Explicit arguments use every selected column but return only one row.
        ctx.measure(
            f"SELECT HASH_AGG({columns}) FROM {trial.config['table']}",
            step="main",
            extra={"column_count": trial.config["column_count"]},
        )

    def teardown(self, ctx: Any) -> None:
        ctx.warehouses.suspend(self.warehouse_for(None))
