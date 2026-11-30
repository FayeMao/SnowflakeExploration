"""Claim: Snowflake keeps min/max metadata for every micro-partition and uses it to skip
partitions that can't contain rows matching a query's filter.

Design: Two copies of LINEITEM with identical rows but different physical layouts: one
written in L_SHIPDATE order (each micro-partition holds a narrow range of dates) and one
in hash order (every micro-partition spans almost the whole date range). The same
one-month filter runs against both. A full scan of the sorted copy is the no-pruning
baseline. A filter of the same selectivity on L_ORDERKEY, which the sort doesn't
follow, checks that pruning depends on the layout matching the filter column, not on
selectivity alone. Scale, warehouse size and the query shape (HASH_AGG over the
matching rows) stay fixed. The metric that answers the claim is
partitions_scanned / partitions_total; bytes scanned and elapsed time should follow it.

Trials: sorted_filter, shuffled_filter, sorted_full_scan, sorted_other_column.
Steps per run: main.
"""
from __future__ import annotations

from typing import Any

from ..experiment import Experiment, Trial

# Params end up in SQL text, so only accept known values.
SCALES = ("TPCH_SF1", "TPCH_SF10", "TPCH_SF100", "TPCH_SF1000")
# The sizes ctx.warehouses accepts.
WAREHOUSE_SIZES = ("XS", "S", "M", "L", "XL")

# Physical layouts of the two copies: name -> ORDER BY used when writing the table.
# The hash order is deterministic, so every batch builds the same "shuffled" table.
LAYOUTS = {
    "sorted": "L_SHIPDATE",
    "shuffled": "HASH(L_ORDERKEY, L_LINENUMBER)",
}

# One month out of the ~83 in LINEITEM (1992-01 to 1998-12), about 1.2% of rows.
DATE_FILTER = "L_SHIPDATE BETWEEN '1995-06-01' AND '1995-06-30'"


class PruningExperiment(Experiment):
    id = "pruning"
    name = "Micro-partition pruning"
    claim = ("Snowflake keeps min/max metadata per micro-partition and uses it to skip "
             "partitions that can't match a query's filter.")
    hypothesis = ("A one-month filter on the date-sorted copy reads only a few percent of "
                  "its micro-partitions, with bytes scanned and elapsed time falling to "
                  "match. The same filter on the shuffled copy, and an equally selective "
                  "filter on an unsorted column, read close to 100% of them, like a full scan.")

    # Pruning itself doesn't depend on caching, but elapsed time does, so empty the
    # warehouse cache before each run to compare times fairly.
    cold_each_run = True

    default_params = {
        # SF10 rather than SF1: SF1 LINEITEM is spread over so few micro-partitions that
        # the scanned/total ratios would be too coarse to read.
        "scale": "TPCH_SF10",
        "warehouse_size": "XS",
    }

    def trials(self) -> list[Trial]:
        scale = self.params["scale"]
        if scale not in SCALES:
            raise ValueError(f"scale must be one of {SCALES}, not {scale!r}")
        size = self.params["warehouse_size"]
        if size not in WAREHOUSE_SIZES:
            raise ValueError(f"warehouse_size must be one of {WAREHOUSE_SIZES}, not {size!r}")

        # Order keys go up to 6,000,000 * SF, so this keeps ~1.25% of rows, close to
        # the one-month date filter. Order keys are unrelated to ship date.
        sf = int(scale.removeprefix("TPCH_SF"))
        orderkey_filter = f"L_ORDERKEY <= {6_000_000 * sf // 80}"

        common = {"scale": scale, "warehouse_size": size}
        return [
            Trial(
                label="sorted_filter",
                config={**common, "layout": "sorted", "where": DATE_FILTER},
                description="One-month ship-date filter on the date-sorted copy",
            ),
            Trial(
                label="shuffled_filter",
                config={**common, "layout": "shuffled", "where": DATE_FILTER},
                description="Same filter on the hash-ordered copy (same rows, no useful min/max)",
            ),
            Trial(
                label="sorted_full_scan",
                config={**common, "layout": "sorted", "where": "TRUE"},
                description="No filter: baseline that reads every partition",
            ),
            Trial(
                label="sorted_other_column",
                config={**common, "layout": "sorted", "where": orderkey_filter},
                description="~1.25% filter on L_ORDERKEY, which the sort doesn't follow",
            ),
        ]

    def _table(self, ctx: Any, layout: str) -> str:
        # NOTE for Ryan: needs ctx.scratch_schema, a fully qualified schema the bench
        # role owns, where experiments can create and drop their own tables.
        return f"{ctx.scratch_schema}.PRUNING_LINEITEM_{self.params['scale']}_{layout.upper()}"

    def setup(self, ctx: Any) -> None:
        # Reject bad params before creating a warehouse or building any table.
        self.trials()
        wh = self.warehouse_for(None)
        ctx.warehouses.ensure(wh, self.params["warehouse_size"])
        ctx.use_warehouse(wh)

        # Build both copies fresh for each batch so the layouts are known. Neither table
        # gets a CLUSTER BY, so automatic clustering never rearranges (or bills for) them.
        source = f"SNOWFLAKE_SAMPLE_DATA.{self.params['scale']}.LINEITEM"
        for layout, order_by in LAYOUTS.items():
            ctx.execute(
                f"CREATE OR REPLACE TABLE {self._table(ctx, layout)} AS "
                f"SELECT * FROM {source} ORDER BY {order_by}"
            )

    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        table = self._table(ctx, trial.config["layout"])
        ctx.measure(
            f"SELECT HASH_AGG(*) FROM {table} WHERE {trial.config['where']}",
            step="main",
            extra={"layout": trial.config["layout"], "where": trial.config["where"]},
        )

    def teardown(self, ctx: Any) -> None:
        try:
            for layout in LAYOUTS:
                ctx.execute(f"DROP TABLE IF EXISTS {self._table(ctx, layout)}")
        finally:
            ctx.warehouses.suspend(self.warehouse_for(None))