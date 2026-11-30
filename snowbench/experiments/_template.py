"""TEMPLATE: copy this file to start a new experiment. README.md in this folder walks through it.

How to use it:
  1. Copy it to snowbench/experiments/<id>.py, where <id> is the experiment's id
     (lowercase snake_case: caching.py for id "caching").
  2. Rename the class, fill in every TODO and delete the comments you don't need.

The example compares aggregating every LINEITEM row with aggregating one year of them.
It's only there to show the shape; replace it with your design.

About ctx: the runner passes it in, and ctx grows with what experiments need. This
template uses ctx.measure(), ctx.execute(), ctx.use_warehouse(), ctx.warehouses.ensure()
and ctx.warehouses.suspend(); snowbench/README.md lists everything ctx can do. If your design needs something else from Snowflake (e.g. resizing a warehouse
mid-run), write the call you'd want, add a comment saying what it should do, and tell Ryan.

Replace this docstring with the experiment's own, in this shape:

    Claim: <the whitepaper claim, in one sentence>.

    Design: <what changes between trials, what stays fixed, which metric answers the claim>.

    Trials: <label>, <label>.  Steps per run: main.

Rules every experiment follows:
  - Talk to Snowflake only through ctx. Never import snowflake.connector or open a
    connection here.
  - The id, trial labels and step names end up in the results tables and on the Grafana
    dashboards. Once real data exists, never rename them.
  - Leave the result cache off unless it's what a trial tests. Otherwise a repeated query is
    answered from the cache and nothing gets measured.
  - Don't measure queries that return many rows; the time would mostly be spent shipping
    them. Wrap the work in an aggregate that returns one row, like SELECT HASH_AGG(...).
    Don't use COUNT(*) over a subquery: the optimizer drops the unused columns.
  - teardown() suspends every warehouse the experiment used and drops any it created, so
    nothing keeps burning trial credits.
  - Tables the experiment builds itself go in ctx.scratch_schema, named after the
    experiment's id, and teardown() drops them.
  - Keep default_params cheap (XS warehouse, TPCH_SF1 or TPCH_SF10). Bigger configurations
    are run on purpose.
"""
from __future__ import annotations

from typing import Any

from ..experiment import Experiment, Trial

# Params end up in SQL text, so only accept known values.
SCALES = ("TPCH_SF1", "TPCH_SF10", "TPCH_SF100", "TPCH_SF1000")


class TemplateExperiment(Experiment):  # TODO: rename, e.g. CachingExperiment
    # ---- identity: saved with the results and shown on the dashboards ------------------
    id = "template"                    # TODO: same as the file name; never rename later
    name = "Template experiment"       # TODO: short title for charts
    claim = "TODO: the whitepaper claim under test, in one sentence."
    hypothesis = "TODO: what the numbers should show if the claim holds."

    # ---- how it's run. These are the defaults: delete lines you don't change. ----------
    default_runs = 3          # measured runs per trial
    cold_each_run = False     # start every run with the bench warehouse's cache empty
    result_cache = False      # Snowflake's 24h result cache (see the rules above)

    # ---- settings the trials depend on. Passing a key that isn't here raises. ----------
    default_params = {
        "scale": "TPCH_SF1",        # schema in SNOWFLAKE_SAMPLE_DATA
        "warehouse_size": "XS",
    }

    def trials(self) -> list[Trial]:
        """The configurations being compared. Nothing has touched Snowflake yet when this
        runs, so it's the place to reject bad params."""
        scale = self.params["scale"]
        if scale not in SCALES:
            raise ValueError(f"scale must be one of {SCALES}, not {scale!r}")
        table = f"SNOWFLAKE_SAMPLE_DATA.{scale}.LINEITEM"
        size = self.params["warehouse_size"]

        # config is saved with the trial, so put every setting that matters in it; run()
        # reads its inputs from there.
        return [
            Trial(
                label="all_rows",   # unique, lowercase; charts show it as "<id>:<label>"
                config={"table": table, "where": "TRUE", "warehouse_size": size},
                description="HASH_AGG over every LINEITEM row",
            ),
            Trial(
                label="one_year",
                config={"table": table, "where": "L_SHIPDATE >= '1998-01-01'",
                        "warehouse_size": size},
                description="HASH_AGG over the 1998 shipments only",
                # If one run saves more than one measurement (e.g. before and after a
                # resize), list the step names here and pass step= to each ctx.measure().
                # steps=("before", "after"),
            ),
        ]

    def setup(self, ctx: Any) -> None:
        """Once per batch, before the first run: create warehouses and tables."""
        # warehouse_for() names the bench warehouse, SNOWBENCH_WH_<ID> by default. Override
        # it if trials need different warehouses (e.g. one per size).
        wh = self.warehouse_for(None)
        ctx.warehouses.ensure(wh, self.params["warehouse_size"])  # create if missing, set size
        ctx.use_warehouse(wh)                                     # run measured queries on it

    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        """One repetition of one trial. run_number counts from 1."""
        # Work that shouldn't be saved, like priming a cache, goes through ctx.execute():
        #   ctx.execute(f"SELECT HASH_AGG(*) FROM {trial.config['table']}")

        # ctx.measure() runs the query, collects its metrics and saves one result row.
        ctx.measure(
            f"SELECT HASH_AGG(*) FROM {trial.config['table']} WHERE {trial.config['where']}",
            step="main",                             # must be one of trial.steps
            extra={"where": trial.config["where"]},  # optional; saved with the result
        )

    def teardown(self, ctx: Any) -> None:
        """Once per batch after the last run, even if a run failed."""
        ctx.warehouses.suspend(self.warehouse_for(None))
