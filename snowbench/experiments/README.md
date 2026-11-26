# Writing an experiment

Each file in this folder is one experiment: one Snowflake claim under test. To start one, copy
[`_template.py`](_template.py) to `<id>.py`, rename the class and fill in the TODOs. This page
explains what the template is doing. The template's docstring has the rules every experiment
follows.

## The idea

An experiment class is a recipe, not a script. It never runs anything by itself. It answers four
questions that the runner asks:

| Method | Question it answers |
|---|---|
| `trials()` | What configurations am I comparing? |
| `setup(ctx)` | What has to exist before the first run? (a warehouse, a table) |
| `run(ctx, trial, run_number)` | What does one measurement of one trial do? |
| `teardown(ctx)` | How do I clean up afterwards? |

`ctx` is the runner's handle to Snowflake. The experiment says *what* to run, and the runner
does the connecting, timing and saving. [`../README.md`](../README.md) lists everything `ctx` can
do.

## What the runner does with it

Roughly this (the runner decides the exact order of runs):

```python
exp = TemplateExperiment()              # merges any settings into default_params
exp.setup(ctx)                          # create the warehouse SNOWBENCH_WH_TEMPLATE, switch to it
for run_number in 1, 2, 3:              # default_runs = 3
    for trial in exp.trials():          # all_rows, one_year
        exp.run(ctx, trial, run_number) # ctx.measure(...) runs one query, saves one result row
exp.teardown(ctx)                       # suspend the warehouse so it stops costing credits
```

## The template's example with its defaults

`trials()` returns two trials that differ only in their `WHERE` clause:

| Trial | SQL that `run()` hands to `ctx.measure()` |
|---|---|
| `template:all_rows` | `SELECT HASH_AGG(*) FROM SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM WHERE TRUE` |
| `template:one_year` | `... WHERE L_SHIPDATE >= '1998-01-01'` |

With 2 trials × 3 runs you get 6 measurements. Each becomes one results row: which trial, which
run, execution time, bytes scanned, cache use, and so on. Grafana then compares the trials.

`HASH_AGG` forces Snowflake to read every row and column it's given, but returns only one row.
That keeps the timing about reading the data, not shipping millions of rows back to Python.

## `self.params` vs `trial.config`

This is the distinction that trips people up:

- **`self.params`** holds settings for the whole experiment, the same for every trial:
  `scale = TPCH_SF1`, `warehouse_size = XS`.
- **`trial.config`** holds what differs between trials, here the `WHERE` clause.

`run()` reads its inputs from `trial.config`, so the same `run()` code serves every trial.

## Example: filling it in for `columnar`

The claim is "Snowflake stores data in columns", so bytes scanned should grow with the number of
columns a query reads. Copying the template, you'd mostly change `trials()` and `run()`:

```python
"""Claim: Snowflake stores data in a columnar format.

Design: HASH_AGG over the first N LINEITEM columns, N = 1, 2, 4, 8, 16, on the same XS
warehouse. If storage is columnar, bytes scanned grows with N.

Trials: 01_cols, 02_cols, 04_cols, 08_cols, 16_cols.  Steps per run: main.
"""
COLUMNS = [
    "L_ORDERKEY", "L_PARTKEY", "L_SUPPKEY", "L_LINENUMBER",
    "L_QUANTITY", "L_EXTENDEDPRICE", "L_DISCOUNT", "L_TAX",
    "L_RETURNFLAG", "L_LINESTATUS", "L_SHIPDATE", "L_COMMITDATE",
    "L_RECEIPTDATE", "L_SHIPINSTRUCT", "L_SHIPMODE", "L_COMMENT",
]


class ColumnarExperiment(Experiment):
    id = "columnar"
    name = "Columnar storage"
    claim = "Data is stored in a columnar format."
    hypothesis = "Bytes scanned grows with the number of columns selected."
    cold_each_run = True    # every trial reads the same table; don't let later runs hit a warm cache

    default_params = {"scale": "TPCH_SF10", "warehouse_size": "XS"}

    def trials(self):
        # (keep the template's scale check here)
        table = f"SNOWFLAKE_SAMPLE_DATA.{self.params['scale']}.LINEITEM"
        return [
            Trial(label=f"{n:02d}_cols",
                  config={"table": table, "columns": COLUMNS[:n]},
                  description=f"HASH_AGG over the first {n} columns")
            for n in (1, 2, 4, 8, 16)
        ]

    def run(self, ctx, trial, run_number):
        cols = ", ".join(trial.config["columns"])
        ctx.measure(f"SELECT HASH_AGG({cols}) FROM {trial.config['table']}")

    # setup() and teardown() stay exactly as in the template
```

That gives 5 trials × 3 runs = 15 measurements. The chart is bytes scanned per trial. If it climbs
with the column count, the claim holds.

## Steps

Most experiments save one measurement per run, so the default step is `"main"` and you can ignore
steps.

A run that saves several measurements needs them. `resize_live` is the example: one run saves
`in_flight` (a query running during the resize), `resize` (how long the resize took) and
`after_resize` (a query on the new size). List those in the trial with
`steps=("in_flight", "resize", "after_resize")` and pass `step=` to each `ctx.measure()`. They
become separate lines on the dashboard.

## Needing something `ctx` doesn't have yet

The runner is being designed around what experiments need. The template uses five `ctx` calls:
`measure`, `execute`, `use_warehouse`, `warehouses.ensure` and `warehouses.suspend`. The
[`ctx` reference](../README.md) lists the rest.

If your design needs something else, such as resizing a warehouse mid-run for `resize_live`,
write the call you'd want, add a comment saying what it should do, and tell Ryan.
