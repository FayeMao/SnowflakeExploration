# snowbench — repo scaffolding brief for agents

Nov 12, 2026 · @Ryan

## Your task and scope

Scaffold the `snowbench` repository: build the runner framework, results schema and tooling completely, implement **one** reference experiment (`columnar`), and leave the other five experiments as **stubs**. Ryan is reviewing the experiment designs with his group today, so their details may change.

**Build fully:**

- Package skeleton, config and auth, SQL execution layer, warehouse manager, metrics collector, results store
- `Experiment` base class, `RunContext`, the runner loop, and the CLI (`list`, `run`, `--dry-run`)
- SQL setup scripts, results schema and views, fake-data generator, key-pair script
- Tests against a fake Snowflake, a GitHub Actions workflow that runs them, and the README

**Do NOT build:**

- Working `run()` logic for `caching`, `pruning`, `scaling_tpch`, `new_warehouse` or `resize_live`. Each is a stub: metadata, the agreed trial labels, a design docstring, and `run()` raising `NotImplementedError`.
- Any trial, step, parameter or SQL beyond what this brief lists. If something seems missing, leave a `TODO(review)` comment instead of inventing it.
- A web app, frontend, TypeScript or Vercel setup. The group chose Grafana reading from Snowflake.

**If a reference prototype is in the workspace** (Ryan's `snowbench.zip`): port its runner core, SQL and tests rather than rewriting them. Port only the `columnar` experiment; reduce the other five to stubs as described in the stub section.

## Project overview

`snowbench` runs controlled experiments that test Snowflake's published performance claims, for COMPSCI 4411A (Databases II) at Western, Group 17. The deadline is a little under a month away.

Each experiment tests one claim from Snowflake's whitepaper "A Detailed View Inside Snowflake": columnar storage, caching, pruning, scaling across warehouse sizes, instant provisioning, and resizing while queries run. A Python runner executes the experiments and writes metrics to tables in Snowflake. Grafana reads views over those tables. Nothing on the web starts queries.

| Area | Owner | Includes |
| --- | --- | --- |
| `snowbench/` package, CLI, experiment classes | Ryan | Runner, metrics collection, writing results tables |
| Results tables (`RUNS`, `TRIALS`, `BATCHES`, `EXPERIMENTS`) | Ryan | The handoff point; changes need agreement from both sides |
| Views, Grafana dashboards | Teammates | Everything that reads the results |
| Analysis and report | Teammates | Verdicts on each claim |

The group will use one Snowflake trial account (Enterprise edition, $400 of credits over 30 days), so cost control matters.

## Core concepts and data model

Four entities, each with a matching table. Use these words consistently in code, comments and docs.

| Entity | Meaning | Example | Relationships |
| --- | --- | --- | --- |
| Experiment | One Snowflake claim under test | `caching` | has many Trials and Batches |
| Trial | One configuration being compared | `caching:warm` | belongs to an Experiment; has many Runs |
| Batch | One invocation of `snowbench run <id>` | `caching-20261120T140000Z-a1b2c3` | belongs to an Experiment; has many Runs |
| Run | One measurement: usually one query in one repetition of one trial | run 2 of `caching:warm` | belongs to one Trial and one Batch |

Worked example: `caching` has 3 trials. `snowbench run caching --runs 3` creates 1 batch containing 3 × 3 = 9 runs. Running it again creates a new batch; nothing is overwritten.

A run can record several **steps** (e.g. `scaling_tpch` records one step per TPC-H query: `q01`, `q03`, ...). The default step is `main`. Measurements that aren't a query (e.g. how long a resize took) are stored as a step with null query metrics, and their numbers go in `CLIENT_WALL_MS` and the `EXTRA` JSON column.

Identifiers: `trial_id` = `<experiment_id>:<label>`. `batch_id` = `<experiment_id>-<UTC timestamp>-<6 hex>`. `run_id` = UUID4.

## Repository layout

Create exactly this structure. Folders the teammates own get a placeholder `README.md` only.

```
snowbench/                      # repo root
├── README.md                   # setup, running, results contract, adding an experiment
├── requirements.txt            # snowflake-connector-python>=3.12, python-dotenv, cryptography, pytest
├── .env.example                # every setting, no real values
├── .gitignore                  # .env, keys/, *.p8, *.pem, results/*.jsonl, __pycache__, .venv
├── .github/workflows/tests.yml # pytest on push + PR, Python 3.11; no Snowflake secrets
├── snowbench/                  # Python package (Ryan)
│   ├── __init__.py             # __version__
│   ├── __main__.py             # python -m snowbench
│   ├── cli.py                  # argparse: list, run
│   ├── config.py               # Settings from .env; auth modes
│   ├── executor.py             # Executor protocol, SnowflakeExecutor, DryRunExecutor
│   ├── warehouse.py            # WarehouseManager, credits-per-hour table
│   ├── metrics.py              # MetricsCollector: query history + operator stats
│   ├── results.py              # RunRecord, JsonlStore, SnowflakeStore, MultiStore
│   ├── experiment.py           # Trial, Experiment, RunContext, run_experiment()
│   ├── tpch.py                 # TPC-H Q1, Q3, Q5, Q6, Q18 against SNOWFLAKE_SAMPLE_DATA
│   └── experiments/
│       ├── __init__.py         # REGISTRY of all six classes
│       ├── columnar.py         # FULL reference implementation
│       ├── caching.py          # stub
│       ├── pruning.py          # stub
│       ├── scaling.py          # stub (id: scaling_tpch)
│       ├── new_warehouse.py    # stub
│       └── resize_live.py      # stub
├── sql/
│   ├── 00_account_setup.sql    # run once as ACCOUNTADMIN
│   ├── 01_results_schema.sql   # tables + views + reader grants (the contract)
│   ├── 90_fake_results.sql     # GENERATED fake data for dashboard work
│   └── 91_delete_fake_results.sql
├── scripts/
│   ├── make_keypair.py         # RSA key pair for key-pair auth
│   └── make_fake_results.py    # writes sql/90_fake_results.sql from REGISTRY
├── tests/
│   ├── __init__.py
│   ├── fakes.py                # FakeSnowflake shared by tests
│   ├── test_runner.py
│   └── test_experiments.py
├── results/.gitkeep            # local JSONL backups land here (git-ignored)
├── grafana/README.md           # teammates: dashboard JSON exports go here
└── docs/README.md              # teammates: report drafts, findings
```

## Runner architecture and measurement rules

Implement all of this fully. Experiment classes never touch Snowflake directly; they call `ctx`, and the runner enforces every rule below.

```
CLI (cli.py)
 └─ opens 2 Snowflake sessions: bench (measured queries) + control (everything else)
 └─ run_experiment(exp, ctx)            # experiment.py
      1. upsert EXPERIMENTS + TRIALS, insert BATCHES row (status RUNNING)
      2. ctx.set_result_cache(exp.result_cache); exp.setup(ctx)
      3. schedule: interleaved (r1 of every trial, then r2...) or grouped
      4. per run: optional warmup (unrecorded) -> optional make_cold() -> exp.run(ctx, trial, n)
             exp.run calls ctx.measure(sql):
               a. ALTER SESSION SET QUERY_TAG = <json>     (bench)
               b. execute sql, don't fetch results          (bench)
               c. QUERY_HISTORY_BY_USER for that query_id   (control, poll until finished)
               d. GET_QUERY_OPERATOR_STATS(query_id)        (control)
               e. estimate credits; write RUNS row + JSONL  (control)
      5. exp.teardown(ctx) in finally; BATCHES status = SUCCESS | FAILED | CANCELLED
```

**Rules the runner must enforce:**

1. **Two sessions.** All metric lookups, result writes and `ALTER/CREATE WAREHOUSE` statements run on the control session, using its own XS warehouse `SNOWBENCH_CTRL_WH`. Only measured and priming queries run on the bench session. Otherwise bookkeeping would warm or queue on the warehouse being measured.
2. **Result cache off** (`USE_CACHED_RESULT = FALSE`) by default on the bench session. An experiment may opt in.
3. **Cold start** when `cold_each_run = True`: suspend the bench warehouse, poll `SHOW WAREHOUSES` until `SUSPENDED`, then `RESUME IF SUSPENDED`. Suspending an already-suspended warehouse is not an error.
4. **After any `CREATE WAREHOUSE`, run `USE WAREHOUSE SNOWBENCH_CTRL_WH` on the control session.** Snowflake makes a newly created warehouse current for the session that created it.
5. **Metrics come from two sources.** `INFORMATION_SCHEMA.QUERY_HISTORY_BY_USER` gives timings, bytes scanned, rows and warehouse size. It does *not* include partitions, cache % or spilling, so also call `GET_QUERY_OPERATOR_STATS` and sum over operators: `pruning.partitions_scanned/total`, `io.bytes_scanned`, `io.percentage_scanned_from_cache` (byte-weighted; it's a 0–1 fraction, stored as 0–100), `spilling.*`. If operator stats fail, log a warning and continue.
6. **Credits estimate** = warehouse credits/hr × `EXECUTION_MS` / 3,600,000, with XS=1, S=2, M=4, L=8, XL=16. It's a per-query compute estimate, not the billed amount.
7. **Every recorded query gets a JSON `QUERY_TAG`** with `app`, `batch`, `exp`, `trial`, `run`, `step` and `warmup`.
8. **The headline runtime metric is `EXECUTION_MS`.** Also store `TOTAL_ELAPSED_MS`, `COMPILATION_MS`, queueing times and client wall time.
9. **Always write a local JSONL log** (`results/<batch_id>.jsonl`) in addition to Snowflake. Dry runs write only the JSONL.
10. **Validate identifiers** (warehouse names: `^[A-Za-z_][A-Za-z0-9_$]*$`) and whitelist enum-like params (sizes, TPC-H scales). Never interpolate free-form user input into SQL.

**`RunContext` API** (what experiment classes may call):

| Method | Purpose |
| --- | --- |
| `measure(sql, *, step, extra)` | Run on bench, wait, collect metrics, store a run |
| `start(sql, *, step)` / `finish(pending, *, extra, timeout_s)` | Async submit, then collect later (needed by `resize_live`) |
| `record(*, step, extra, **fields)` | Store a non-query measurement |
| `execute(sql)` | Unrecorded bench query (priming, setup DDL) |
| `use_warehouse(name)`, `set_result_cache(bool)` | Bench session settings |
| `warehouses.ensure / create / resize(wait=) / suspend / resume / make_cold / drop` | Warehouse lifecycle on the control session |
| `sleep(s)` | Skipped in dry runs |
| `bench_schema` | `<database>.BENCH`, for tables an experiment builds itself |

## Experiment interface and stubs

All six experiments are registered from day one, so the CLI, fake data and dashboards can use the final IDs and trial labels. Only `columnar` gets a working `run()`.

**Base class** (`experiment.py`):

```python
class Experiment(ABC):
    id: str; name: str; claim: str; hypothesis: str
    default_runs = 3
    warmup_runs = 0
    cold_each_run = False
    result_cache = False
    order = "interleaved"          # or "grouped"
    default_params: dict = {}      # overridable via --param key=value; unknown keys raise

    def trials(self) -> list[Trial]: ...                         # abstract
    def run(self, ctx, trial, run_number) -> None: ...           # abstract
    def warehouse_for(self, trial) -> str: ...                   # default SNOWBENCH_WH_<ID>
    def setup(self, ctx) -> None: ...
    def teardown(self, ctx) -> None: ...
```

**Reference implementation: `columnar` (build fully).** Trials `01_cols`, `02_cols`, `04_cols`, `08_cols`, `16_cols`. Each run cold-starts, then measures `SELECT HASH_AGG(<first N LINEITEM columns>) FROM SNOWFLAKE_SAMPLE_DATA.TPCH_SF10.LINEITEM` on an XS warehouse. Use `HASH_AGG`, not `SELECT cols` (returning 60M rows would time the transfer) and not `COUNT(*)` over a subquery (the optimizer drops unused columns). Params: `scale` (whitelisted TPC-H schemas), `warehouse_size`, `column_counts`.

**Stubs (do not implement `run()`).** Each stub file must have:

1. Final `id`, `name`, `claim`, `hypothesis`, plus `default_params` exactly as listed below
2. `trials()` returning exactly the labels below, with a minimal `config` dict
3. A module docstring summarizing the design in the table, marked `DESIGN UNDER GROUP REVIEW`
4. `run()` raising `NotImplementedError("<id>: under group review, not implemented yet")`
5. No `setup()` or `teardown()` beyond the base defaults

| ID | Claim | Trial labels | Steps per run | Default params | Design summary for the docstring |
| --- | --- | --- | --- | --- | --- |
| `caching` | Warehouses cache data from the storage layer | `cold`, `warm`, `result_cache` | `main` | `warehouse_size=S`, `scale=TPCH_SF10`, `query=1` | Cold: fresh cache. Warm: prime once, then measure. Result cache: cache on and primed. Compare execution ms and cache %. |
| `pruning` | Micro-partition metadata skips irrelevant data | `random_day`, `random_month`, `sorted_day`, `sorted_month` | `main` | `scale=TPCH_SF10`, `warehouse_size=XS`, `build_size=M`, `rebuild=false` | Two copies of LINEITEM (sorted by `L_SHIPDATE`, shuffled); filter on 1 day / 1 month; compare partitions scanned / total. |
| `scaling_tpch` | Each size step doubles speed for the same credits | `XS`, `S`, `M`, `L` | `q01`, `q03`, `q05`, `q06`, `q18` | `scale=TPCH_SF100`, `sizes=XS,S,M,L`, `queries=1,3,5,6,18` | One warehouse per size, cold each run, TPC-H queries in sequence; compare runtime and credits per query. |
| `new_warehouse` | New warehouses query existing data immediately | `existing_xs`, `new_xs`, `new_m` | `first_query`, `end_to_end` | `scale=TPCH_SF10`, `query=6`, `new_sizes=XS,M` | Create a uniquely named warehouse, query immediately, record provisioning and time to first result, drop it. |
| `resize_live` | Compute resizes on the fly without disruption | `baseline_small`, `baseline_large`, `resize` | `main` / `in_flight`, `resize`, `after_resize` | `small=XS`, `large=L`, `scale=TPCH_SF100`, `query=1`, `resize_after_s=15` | Start a long query async on XS, resize to L with `WAIT_FOR_COMPLETION`, resubmit; compare to both baselines. |

Build `tpch.py` fully even though only stubs use it yet: TPC-H Q1, Q3, Q5, Q6 and Q18 with standard validation parameters, a `query(n, scale)` helper and a scale whitelist (`TPCH_SF1`, `SF10`, `SF100`, `SF1000`).

## Results schema contract

`sql/01_results_schema.sql` creates schema `SNOWBENCH.RESULTS` (run as `SNOWBENCH_ROLE`). Everything is idempotent (`CREATE ... IF NOT EXISTS`, `CREATE OR REPLACE VIEW`). Column names are the contract with the dashboards.

| Table | Key | Columns |
| --- | --- | --- |
| `EXPERIMENTS` | `EXPERIMENT_ID` | `NAME`, `CLAIM`, `HYPOTHESIS`, `UPDATED_AT` |
| `TRIALS` | `TRIAL_ID` | `EXPERIMENT_ID`, `LABEL`, `SORT_ORDER`, `DESCRIPTION`, `CONFIG` (VARIANT), `UPDATED_AT` |
| `BATCHES` | `BATCH_ID` | `EXPERIMENT_ID`, `STARTED_AT`, `FINISHED_AT`, `STATUS`, `RUNS_PER_TRIAL`, `IS_OFFICIAL`, `PARAMS` (VARIANT), `GIT_SHA`, `NOTES`, `RUNNER_VERSION` |
| `RUNS` | `RUN_ID` | `BATCH_ID`, `EXPERIMENT_ID`, `TRIAL_ID`, `RUN_NUMBER`, `STEP`, `QUERY_ID`, `STATUS`, `ERROR_MESSAGE`, `WAREHOUSE_NAME`, `WAREHOUSE_SIZE`, `WAREHOUSE_TYPE`, `STARTED_AT`, `ENDED_AT`, `TOTAL_ELAPSED_MS`, `COMPILATION_MS`, `EXECUTION_MS`, `QUEUED_PROVISIONING_MS`, `QUEUED_OVERLOAD_MS`, `BYTES_SCANNED`, `ROWS_PRODUCED`, `PARTITIONS_SCANNED`, `PARTITIONS_TOTAL`, `PCT_SCANNED_FROM_CACHE` (0–100), `BYTES_SPILLED_LOCAL`, `BYTES_SPILLED_REMOTE`, `ESTIMATED_CREDITS`, `CLIENT_WALL_MS`, `EXTRA` (VARIANT), `RECORDED_AT` |

| View | Grain | Purpose |
| --- | --- | --- |
| `V_RUNS` | run | `RUNS` joined to trial label, sort order, config, experiment name, `IS_OFFICIAL` |
| `V_TRIAL_SUMMARY` | batch × trial × step | count, failures, median/avg/stddev/min/max `EXECUTION_MS`, avg bytes, partitions, cache %, credits |
| `V_CURRENT_BATCH` | experiment | newest official successful batch, else newest successful batch |
| `V_CURRENT_SUMMARY` | as `V_TRIAL_SUMMARY` | filtered to the current batch; the default dashboard source |

**Rules:**

- Writes use `MERGE` for `EXPERIMENTS` and `TRIALS`, and `INSERT ... SELECT` with `PARSE_JSON(%s)` for VARIANT columns. Snowflake rejects `PARSE_JSON` inside `INSERT ... VALUES`, and `MERGE ... WHEN NOT MATCHED THEN INSERT` takes `VALUES`, so put JSON in the `USING` subquery.
- Grant `SNOWBENCH_READER` usage plus `SELECT` on all and future tables and views (for Grafana).
- Fake data: `scripts/make_fake_results.py` reads labels and steps from `REGISTRY`, so it covers the stubs too. Every fake `BATCH_ID` starts with `FAKE-`. `91_delete_fake_results.sql` removes it.

## Config, auth and Snowflake setup

Snowflake no longer accepts password-only logins for programmatic users, so key-pair auth is the default. No live Snowflake account exists yet, and your sandbox probably can't reach Snowflake anyway. Nothing you build may require a live connection to run its tests.

**`.env` settings** (load with `python-dotenv`; validate and raise a clear `ConfigError`):

| Variable | Default | Notes |
| --- | --- | --- |
| `SNOWFLAKE_ACCOUNT` | — | required, `ORG-ACCOUNT` form |
| `SNOWFLAKE_USER` | `SNOWBENCH_RUNNER` | required |
| `SNOWFLAKE_ROLE` | `SNOWBENCH_ROLE` |  |
| `SNOWFLAKE_AUTH` | `keypair` | `keypair` \| `pat` \| `externalbrowser` |
| `SNOWFLAKE_PRIVATE_KEY_FILE` | — | required for keypair; connector arg `private_key_file` |
| `SNOWFLAKE_PRIVATE_KEY_PASSWORD` | — | optional; connector arg `private_key_file_pwd` |
| `SNOWFLAKE_TOKEN` | — | for pat: `authenticator="PROGRAMMATIC_ACCESS_TOKEN"`, `token=` |
| `SNOWBENCH_DATABASE` | `SNOWBENCH` |  |
| `SNOWBENCH_SCHEMA` | `RESULTS` |  |
| `SNOWBENCH_CONTROL_WAREHOUSE` | `SNOWBENCH_CTRL_WH` |  |

**`sql/00_account_setup.sql`** (run once by a human as ACCOUNTADMIN) creates:

- Resource monitor `SNOWBENCH_MONITOR`: `CREDIT_QUOTA = 100`, notify at 50% and 80%, suspend at 100%, set on the account
- A commented-out `CREATE DATABASE SNOWFLAKE_SAMPLE_DATA FROM SHARE SFC_SAMPLES.SAMPLE_DATA`, for accounts that lack it
- Role `SNOWBENCH_ROLE`: `CREATE WAREHOUSE` on the account, `IMPORTED PRIVILEGES` on sample data, ownership of database `SNOWBENCH`
- Warehouse `SNOWBENCH_CTRL_WH` (XS, auto-suspend 60 s, initially suspended)
- User `SNOWBENCH_RUNNER` (`TYPE = SERVICE`, `RSA_PUBLIC_KEY = '<PASTE_RUNNER_PUBLIC_KEY>'`)
- Read-only role `SNOWBENCH_READER` and user `SNOWBENCH_GRAFANA` (`TYPE = SERVICE`, key-pair), with usage on the control warehouse

**`scripts/make_keypair.py <name>`** writes `keys/<name>_rsa_key.p8` (PKCS8, unencrypted) and `.pub` using `cryptography`, then prints the public key body to paste. It refuses to overwrite an existing key. Never generate or commit real keys yourself.

## Testing and dry runs

All tests run offline in under a few seconds with `pytest -q`. Put a `FakeSnowflake` in `tests/fakes.py`: it hands out executor objects named `bench` and `control`, logs every statement with the session that ran it, returns query IDs for bench `SELECT`s, and returns canned rows for `QUERY_HISTORY_BY_USER`, `GET_QUERY_OPERATOR_STATS` and `SHOW WAREHOUSES`. Patch `time.sleep` to a no-op in tests.

**Required tests:**

- `columnar` end to end: correct run count, interleaved order, metrics mapped onto `RunRecord` (bytes, execution ms, cache % normalized to 0–100, credits estimate), `USE_CACHED_RESULT = FALSE` sent, one suspend per cold start plus teardown, a query tag before every measured query, batch closed as `SUCCESS`, JSONL written
- Session discipline: history lookups, `ALTER/CREATE WAREHOUSE`, `INSERT` and `MERGE` only ever run on the control session
- `USE WAREHOUSE SNOWBENCH_CTRL_WH` runs on control right after every `CREATE WAREHOUSE`
- An exception inside `run()` marks the batch `FAILED` and re-raises
- Unknown `--param` keys, out-of-range column counts and non-whitelisted scales raise `ValueError`
- Helpers: credits-per-hour table, credit estimate, cache-percent normalization (fraction to percent; a value > 1 is treated as already a percent)
- Every registered experiment: `trials()` returns exactly the labels in the stub table
- Every stub: running it raises `NotImplementedError` and its batch ends `FAILED`
- CLI: `python -m snowbench list` shows all six; `run columnar --dry-run --runs 1` prints the SQL and exits 0; `run caching --dry-run` exits non-zero with a clear "not implemented yet" message, not a traceback
- Fake data: the generator runs and emits rows for all six experiments using the registry labels

**CI:** `.github/workflows/tests.yml` runs `pip install -r requirements.txt && pytest -q` on Python 3.11 for every push and pull request. No Snowflake secrets in CI.

## Conventions and guardrails

**Code:**

- Python 3.11+, `from __future__ import annotations`, type hints, dataclasses. No dependencies beyond `requirements.txt`.
- Keep modules small and single-purpose, as in the layout. Comments explain *why* (e.g. why two sessions), not what.
- The CLI catches `NotImplementedError` from a stub and prints `<id> is under group review and not implemented yet`, exiting with code 2.
- Experiment IDs, trial labels, step names and results column names are a contract with the dashboards. Never rename them.

**Never:**

- Commit `.env`, keys, `*.p8`, `*.pem` or JSONL results
- Connect to a real Snowflake account, or add tests that need one
- Implement `run()` logic for the five stubbed experiments, or flesh out their designs beyond the stub table
- Change the results schema, add tables (e.g. a findings table) or add views beyond those listed without asking Ryan
- Add a web app, TypeScript, Vercel config or any service that starts queries from the web
- Leave a bench warehouse Large or running in teardown; teardowns suspend

**Git:** small commits with clear messages (e.g. `runner: add cold-start handling`), on a branch with a pull request to `main` when the repo has a remote. Write the README for teammates who have never seen the code: setup steps, how to run a dry run, the results contract, how to add an experiment, and a budget table of credits per warehouse size.

**When unsure:** leave a `TODO(review): <question>` comment and list it in your final summary rather than guessing.

## Definition of done

The scaffold is done when every box below is true. End with a short summary: what you built, the test count, and every `TODO(review)` you left.

- [ ] Repo matches the layout section; `.gitignore` covers secrets and results
- [ ] `pip install -r requirements.txt && pytest -q` passes offline
- [ ] `python -m snowbench list` shows all six experiments with their trial labels
- [ ] `python -m snowbench run columnar --dry-run --runs 1` prints the expected SQL and exits 0
- [ ] `python -m snowbench run caching --dry-run` exits 2 with the "under group review" message
- [ ] The five stubs contain only metadata, `trials()`, a design docstring and `run()` raising `NotImplementedError`
- [ ] `sql/00_account_setup.sql` and `sql/01_results_schema.sql` match the contract sections; `sql/90_fake_results.sql` is regenerated from the registry
- [ ] CI workflow runs pytest on push and pull request
- [ ] README covers setup, dry runs, the results contract, adding an experiment, and the budget table
- [ ] No secrets, keys or live Snowflake calls anywhere in the repo or tests
