# `ctx`: how experiments talk to Snowflake

Every experiment method that touches Snowflake receives a `ctx` (a `RunContext`, defined in
[`context.py`](context.py)). Experiments never connect to Snowflake themselves. They say what
SQL to run, and `ctx` runs it, times it, collects its metrics and saves the result.

This page is the reference for `ctx`. To write an experiment, start with
[`experiments/README.md`](experiments/README.md).

## Quick reference

| Call | Runs on | Saves a result? | Use it for |
|---|---|---|---|
| `ctx.measure(sql, step=, extra=)` | bench | yes, one row | the query a trial is measuring |
| `ctx.measure_async(sql, step=, extra=)` | bench | yes, one row, from `.result()` | a measured query that keeps running while the run does other work |
| `ctx.execute(sql)` | bench | no | priming a cache, creating a table, reading a value back |
| `ctx.use_warehouse(name)` | bench | no | choosing the warehouse queries run on |
| `ctx.scratch_schema` | control (once) | no | where to create tables the experiment builds itself |
| `ctx.warehouses.ensure(name, size)` | control | no | creating a warehouse, or setting its size |
| `ctx.warehouses.suspend(name)` | control | no | stopping a warehouse (every teardown) |
| `ctx.warehouses.resume(name)` | control | no | starting it again |
| `ctx.warehouses.make_cold(name)` | control | no | emptying its local cache |
| `ctx.warehouses.drop(name)` | control | no | deleting a warehouse the experiment created |
| `ctx.warehouses.state(name)` | control | no | checking whether it's `"STARTED"`, `"SUSPENDED"`, ... (`None` if missing) |

Sizes are `XS`, `S`, `M`, `L` and `XL`. Warehouse names must be plain identifiers (letters,
digits, `_`, `$`). Anything else raises `ValueError` before any SQL is sent.

## Two sessions

`ctx` holds two Snowflake sessions, so the bookkeeping never disturbs what's being measured:

- **bench** runs your queries (`measure`, `measure_async`, `execute`) on the warehouse you picked
  with `use_warehouse()`.
- **control** runs everything else on its own small warehouse (`SNOWBENCH_CTRL_WH`):
  warehouse commands, metric lookups and saving results.

If the metric lookups ran on the bench warehouse, they would warm its cache and add to its
credits, and the next measurement would be off. You never choose a session: each call always
uses the one in the table above.

## `ctx.measure()`

```python
row = ctx.measure(sql, params=None, *, step="main", extra=None)
```

Runs one query and saves one result row. Behind the scenes it:

1. tags the query with its batch, trial, run and step, so you can find it in Snowsight's query
   history,
2. runs it on the bench session and waits for it to finish, without pulling its rows into
   Python,
3. looks up its metrics on the control session: timings, bytes and warehouse from query history
   (waiting up to 90 s for history to catch up), and partitions, cache use and spilling from the
   query's operator stats,
4. saves the row to `results/<batch_id>.jsonl`, then to the `RUNS` table.

It returns the row (a `RunRow`, defined in [`results.py`](results.py)), so `run()` can use the
numbers:

```python
row = ctx.measure(f"SELECT HASH_AGG(*) FROM {table}")
print(row.status, row.execution_ms, row.bytes_scanned)
```

### What a row holds

| Group | Fields |
|---|---|
| Which measurement | `run_id`, `batch_id`, `experiment_id`, `trial_id` (`<id>:<label>`), `run_number`, `step` |
| The query | `query_id` (search for it in Snowsight to see the query profile), `status`, `error_message`, `warehouse_name`, `warehouse_size`, `warehouse_type` |
| Time | `execution_ms` (the main number), `compilation_ms`, `queued_provisioning_ms`, `queued_overload_ms`, `total_elapsed_ms`, `started_at`, `ended_at`, `client_wall_ms` (timed from Python, includes the network) |
| Data read | `bytes_scanned`, `rows_produced`, `partitions_scanned`, `partitions_total`, `pct_scanned_from_cache` (0-100), `bytes_spilled_local`, `bytes_spilled_remote` |
| Cost | `estimated_credits`: the warehouse size's credits per hour × `execution_ms`. That's what the query used, not what was billed (billing has a 60 s minimum each time a warehouse starts) |
| Yours | `extra`: the dict you passed |

A metric Snowflake didn't report stays `None`.

### `step`

Most runs save one measurement, so `step` defaults to `"main"` and you can leave it out. When
one run saves several measurements, list their names in the trial
(`Trial(..., steps=("before", "after"))`) and pass one to each call:
`ctx.measure(sql, step="before")`. A name that isn't in the trial's `steps` raises
`ValueError`, because the dashboards group by step name and a typo would quietly make a new line.

### `extra`

`extra` holds anything specific to your experiment that the standard fields don't cover, as a
dict of plain values (strings, numbers, booleans, lists). It's saved in the `EXTRA` column, e.g.
`extra={"columns": 4}`. Keep the keys stable once real data exists; the dashboards query them by
name.

### When the query fails

`measure()` doesn't raise when the query fails. It saves a row with `status` set to
`FAILED_WITH_ERROR` (or `CLIENT_ERROR` if Snowflake rejected the query before giving it an ID)
and the reason in `error_message`, returns it, and the batch carries on. Check `row.status` if
later steps depend on it.

It does raise for mistakes in the experiment itself:

- `RuntimeError` when it's called outside `run()` (use `ctx.execute()` in `setup()`), or before
  `ctx.use_warehouse()`,
- `ValueError` when the step isn't one of the trial's `steps`.

### Writing the SQL

- Return one row. Wrap the work in an aggregate like `SELECT HASH_AGG(...)`, as the template's
  rules say. `measure()` never fetches the result, but a big one still has to be produced.
- Values can be passed as parameters with `%s` placeholders:
  `ctx.measure("SELECT HASH_AGG(*) FROM T WHERE L_SHIPDATE >= %s", ("1998-01-01",))`.
  Table and column names can't be parameters; build them only from values you've checked, like
  the template's `SCALES`. When you pass parameters, write a literal `%` as `%%`.

## `ctx.measure_async()`

```python
pending = ctx.measure_async(sql, params=None, *, step="main", extra=None)
pending.wait_until_running(timeout_s=60)   # block until Snowflake reports it RUNNING
row = pending.result()                      # wait for it to finish, save one row
```

Submits one query on the bench session and returns immediately, instead of waiting the way
`measure()` does. Use it when the run has to do something else while that query is still
running. `resize_live` resizes the warehouse mid-scan this way.

`wait_until_running()` polls Snowflake until the query is `RUNNING`. A query that has already
finished, or failed before it could run, returns at once. If it is still queued when
`timeout_s` elapses (60 s by default), it raises `TimeoutError`.

`result()` waits for the query to finish, then does what `measure()` does after its query:
collects metrics, writes the JSONL line and the `RUNS` row, and returns the `RunRow`. It counts
as that step's one measurement. A failed query is saved, not raised, same as `measure()`.
Calling `result()` again returns that same row.

`client_wall_ms` runs from the submission until `result()` sees the query finish, so time the
caller spent in between is included. `execution_ms` is still Snowflake's own number.

It raises the same `RuntimeError` and `ValueError` as `measure()` for a call outside `run()`,
a missing `use_warehouse()`, or an unknown step.

## `ctx.execute()`

```python
result = ctx.execute(sql, params=None)
result.query_id    # the query's ID
result.rows        # a list of dicts, one per row, keyed by UPPERCASE column name
```

Runs SQL on the bench session and returns its rows. Nothing is saved. Use it for work around
the measurement:

```python
ctx.execute(f"SELECT HASH_AGG(*) FROM {table}")                  # warm the cache, unmeasured
n = ctx.execute("SELECT COUNT(*) AS N FROM MY_TABLE").rows[0]["N"]
```

Unlike `measure()`, a failing statement raises `QueryError` (from `snowbench.executor`; it has
the `.query_id`). If setup work fails, the run shouldn't carry on as if it worked.

It runs on the bench warehouse, so it warms that warehouse's cache and uses its credits. That's
the point when priming, but bear it in mind for anything else.

## `ctx.use_warehouse(name)`

Points the bench session at a warehouse. From then on, `measure()`, `measure_async()` and
`execute()` run there. Call it in `setup()` after `ensure()`, or in `run()` when trials use
different warehouses.

`measure()` and `measure_async()` refuse to run until it has been called. Otherwise queries
would run on the session's default warehouse, which for the runner's Snowflake user is the
control warehouse.

## `ctx.scratch_schema`

The fully qualified name of a schema for tables an experiment builds itself (`SNOWBENCH.SCRATCH`),
e.g. pruning's sorted and shuffled copies of LINEITEM:

```python
table = f"{ctx.scratch_schema}.PRUNING_LINEITEM_SORTED"
ctx.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM {source} ORDER BY L_SHIPDATE")
...
ctx.execute(f"DROP TABLE IF EXISTS {table}")      # in teardown()
```

- It's created the first time it's used, so it needs no setup SQL.
- Prefix table names with the experiment's id, so experiments never collide.
- Drop your tables in `teardown()`. They're stored for as long as they exist.
- It's a transient schema with no Time Travel: a dropped table is gone immediately, rather than
  kept (and billed as storage) for Snowflake's 7-day Fail-safe. Nothing in it is backed up, so
  never put results there; those go through `measure()`.

## `ctx.warehouses`

- **`ensure(name, size)`** creates the warehouse if it doesn't exist (suspended, auto-suspend
  after 60 s, auto-resume on), then sets its size. It's safe to call on every batch.
- **`suspend(name)`** suspends it and waits until Snowflake reports it suspended (up to 120 s,
  then `TimeoutError`). A warehouse that's already suspended is fine. Every `teardown()` calls
  this.
- **`resume(name)`** starts it if it's suspended. You rarely need it: the next query starts the
  warehouse anyway, but then the start-up time lands inside that measurement
  (`queued_provisioning_ms`).
- **`make_cold(name)`** suspends, then resumes. Suspending drops the warehouse's local disk
  cache, so the next query reads from remote storage. Snowflake doesn't promise the cache is
  gone, so check `pct_scanned_from_cache`. When an experiment sets `cold_each_run = True`, the
  runner calls this before every run.
- **`drop(name)`** deletes the warehouse. Use it only on warehouses the experiment created for
  itself (e.g. `new_warehouse`).
- **`state(name)`** returns `"STARTED"`, `"SUSPENDED"`, `"RESUMING"`, `"SUSPENDING"`, or
  `None` if there's no such warehouse.

Two Snowflake quirks are handled for you. Creating a warehouse makes it the creating session's
current warehouse, so `ensure()` switches the control session back to its own. And
`SHOW WAREHOUSES LIKE` treats `_` as a wildcard, so `state()` matches the exact name.

## Running from Python

The CLI (`python -m snowbench run <id>`, see the [README](../README.md#running-an-experiment)) is
the normal way to run a batch. Underneath, it does what's below, which is handy in a notebook or a
script. This runs real queries on an XS warehouse, so it uses a few credits. The README's
[Setup](../README.md#setup) covers the account side.

1. Copy `.env.example` to `.env` and fill in the account and key settings.
2. Check the connection:

   ```bash
   python -c "from snowbench.executor import connect; print(connect('bench').execute('SELECT CURRENT_USER(), CURRENT_ROLE()'))"
   ```

3. Run every trial of an experiment once:

   ```python
   from snowbench.context import open_context
   from snowbench.experiments._template import TemplateExperiment
   from snowbench.runner import run_batch

   exp = TemplateExperiment()
   with open_context(exp, to_snowflake=False) as ctx:   # save to the JSONL file only
       run_batch(exp, ctx, runs=1)

   for row in ctx.rows:
       print(row.trial_id, row.status, row.execution_ms, row.bytes_scanned, row.query_id)
   ```

The rows are also in `results/<batch_id>.jsonl`. To check the numbers, find the query ID in
Snowsight's query history and compare with its query profile.

To check `ctx` itself against your account (connection, metrics, query tags, warehouse
commands, the `RUNS` insert), run `pytest -v --snowflake tests/test_snowflake.py`. It uses a
few minutes of XS warehouses and drops the ones it creates.

Leaving out `to_snowflake=False` writes the batch to the results tables too, and it shows up on
the dashboards as the newest batch. Do that only for batches you mean to keep.

## Testing an experiment offline

[`tests/test_experiments.py`](../tests/test_experiments.py) already runs every experiment
through the runner and `ctx` this way, on a fake Snowflake, and checks the template's rules (`pytest -v tests/test_experiments.py`).
Write your own test only for checks specific to your experiment. Add `--snowflake` to run the
same checks on the real account (see [`experiments/README.md`](experiments/README.md#checking-your-experiment)).

[`tests/fakes.py`](../tests/fakes.py) has `FakeSnowflake`, which pretends to be Snowflake well
enough to drive `ctx`. Tests that use it need no account, so they run in CI:

```python
# tests/test_my_experiment.py
from snowbench.experiments.my_experiment import MyExperiment
from snowbench.runner import run_batch

from .fakes import FakeSnowflake, make_context


def test_my_experiment_runs(tmp_path):
    fake, exp = FakeSnowflake(), MyExperiment()
    ctx = make_context(fake, tmp_path, experiment_id=exp.id)
    run_batch(exp, ctx, runs=1)

    assert all(r.status == "SUCCESS" for r in ctx.rows)
    assert fake.warehouses[exp.warehouse_for(None)]["state"] == "SUSPENDED"
```

`fake.statements("bench")` lists the SQL each session ran. The fake's metrics are made up, so
test what your experiment sends and saves, not the numbers. Its docstring lists the SQL it
understands.

## The runner

`open_context()` builds a `ctx` for one batch, and `run_batch()` (in [`runner.py`](runner.py))
runs the batch through it:

```python
from snowbench.context import open_context
from snowbench.runner import run_batch

with open_context(exp) as ctx:
    run_batch(exp, ctx, runs=3, is_official=False, notes=None)
```

`open_context()`:

- reads `.env` and raises `ConfigError` (from `snowbench.config`) naming any missing setting,
- opens the control session on `SNOWBENCH_CONTROL_WAREHOUSE`, and the bench session with no
  warehouse and the result cache set by the experiment's `result_cache` (off unless the
  experiment tests it),
- saves rows to the JSONL file, then the results tables. `to_snowflake=False` gives JSONL only,
- makes a batch ID like `template-20261126T140000Z-a1b2c3`, unless one is passed in.

`run_batch()`:

1. writes the experiment and its trials to `EXPERIMENTS` and `TRIALS` (updating them if they
   exist), and a `BATCHES` row with status `RUNNING`, the params, the git commit and `notes`.
   The dashboard views join every `RUNS` row to these, so without them no run would show up,
2. calls `setup()`, then `run()` for every trial, interleaved: run 1 of every trial, then
   run 2, and so on, so drift over the batch is spread across trials. With
   `cold_each_run = True` it calls `ctx.warehouses.make_cold()` before each run,
3. calls `teardown()` even if something failed,
4. sets the batch's status: `SUCCESS`, `FAILED` if `setup()`, `run()` or `teardown()` raised
   (the exception is re-raised), or `CANCELLED` on Ctrl+C. Rows measured before a failure are
   kept,
5. returns `ctx.rows`, every row saved in the batch.

`runs` defaults to the experiment's `default_runs`. `is_official=True` marks the batch the
report uses; the dashboards show the newest official batch, or the newest successful one if
none is official.

## Troubleshooting

| You see | What it means |
|---|---|
| `RuntimeError: call ctx.use_warehouse() ...` | `setup()` didn't pick a bench warehouse |
| `RuntimeError: measure() can only be called from run()` | `measure()` or `measure_async()` was called in `setup()` or `teardown()`; use `execute()` there |
| `TimeoutError: query ... still ... after 60s` | an async query never reached `RUNNING` (stuck queued or resuming) |
| `ValueError: step 'x' is not one of [...]` | add the step to the trial's `steps`, or fix the typo |
| `ValueError: unsafe identifier` or `unknown warehouse size` | names must be plain identifiers, sizes `XS` to `XL` |
| row with `status = FAILED_WITH_ERROR` | the SQL failed; `error_message` says why, and the query ID opens the profile in Snowsight |
| warning `query history for ... not final after 90s` | Snowflake's history hadn't caught up; the row is saved with whatever was there |
| warning `GET_QUERY_OPERATOR_STATS failed` | the partition, cache and spilling fields are empty. Usually the role lacks MONITOR on that warehouse (ones `ensure()` created are fine) |
| `TimeoutError: warehouse ... still ... after 120s` | the suspend didn't finish; check the warehouse in Snowsight |
| `ConfigError: ...` | `.env` is missing a setting; the message names it |
| batch `FAILED` in `BATCHES` | `setup()`, `run()` or `teardown()` raised; the traceback says which. Rows measured before it are kept |
