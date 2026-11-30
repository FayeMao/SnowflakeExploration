# Snowflake bench marks

Controlled experiments that test Snowflake's published performance claims from the
whitepaper *A Detailed View Inside Snowflake*. COMPSCI 4411A (Databases II), Western, Group 17.

A Python runner executes the experiments and writes metrics to tables in Snowflake.
Grafana reads views over those tables. Nothing on the web starts queries, so trial credits
can't be burned by accident and every measurement runs under controlled conditions.

> **Status:** the runner, `ctx`, CLI and results schema are built and tested end to end against
> Snowflake. `columnar`, `caching`, `pruning` and `scaling_tpch` are implemented.

## Planned experiments

| Experiment | Claim under test |
|---|---|
| `columnar` | Data is stored in a columnar format |
| `caching` | Warehouses cache data from the storage layer |
| `pruning` | Micro-partition metadata skips irrelevant data |
| `scaling_tpch` | Each size step doubles speed for the same credits |
| `new_warehouse` | New warehouses query existing data immediately |
| `resize_live` | Compute resizes on the fly without disruption |

## Concepts

Use these words consistently in code, docs and the report.

| Entity | Meaning | Example |
|---|---|---|
| **Experiment** | One Snowflake claim under test | `caching` |
| **Trial** | One configuration being compared | `caching:warm` |
| **Batch** | One invocation of `snowbench run <id>` | `caching-20261120T140000Z-a1b2c3` |
| **Run** | One measurement: usually one query in one repetition of one trial | run 2 of `caching:warm` |

## Architecture

How the pieces will interact: Python on the left, Snowflake on the right.

![Architecture sketch. The CLI starts the runner, which loops over every trial and run. The experiment class says what SQL to run, and ctx.measure runs it on the bench warehouse, reads its metrics from query history, and saves one RUNS row to the results tables. Grafana reads the results tables.](arch-sketch-2.svg)

1. The **CLI** (`snowbench run <experiment>`) starts the **runner**, which loops over every
   trial × run.
2. For each run, the **experiment class** says what SQL to run and hands it to
   `ctx.measure(sql)`, which does three things (numbered in the sketch):
   1. executes the query on the **bench warehouse**,
   2. reads its timings, bytes scanned and cache use from **query history**,
   3. saves one `RUNS` row to the **results tables**.
3. **Grafana** reads the results tables. Nothing in Grafana starts queries.

## Writing an experiment

Start from [`snowbench/experiments/_template.py`](snowbench/experiments/_template.py). It's an
example experiment with every part explained, plus the rules all experiments follow.

1. Copy it to `snowbench/experiments/<id>.py` and rename the class.
2. Fill in the TODOs (`id`, `name`, `claim`, `hypothesis`), then write `trials()` and `run()`.

[`snowbench/experiments/README.md`](snowbench/experiments/README.md) walks through the template
with a worked example, and [`snowbench/README.md`](snowbench/README.md) is the reference for
`ctx`, the object experiments use to run SQL.

The runner (`snowbench/runner.py`) runs them; you never call it from an experiment.

## Running an experiment

Once the account is set up ([Setup](#setup) below):

```bash
python -m snowbench list                                  # experiments, trials, default params
python -m snowbench run caching --runs 1 --local          # try it: results/<batch>.jsonl only
python -m snowbench run caching --param scale=TPCH_SF10 --runs 5 --official   # the batch the report uses
```

| Option | What it does |
|---|---|
| `--runs N` | runs per trial (default: the experiment's `default_runs`) |
| `--param key=value` | overrides a default param; repeat it for several. Lists are comma-separated: `--param warehouse_sizes=XS,S,M` |
| `--official` | marks the batch as the one the report uses; the dashboards show the newest official batch per experiment |
| `--notes "..."` | saved with the batch (why it was run, what changed) |
| `--local` | saves to `results/<batch>.jsonl` only, never the results tables. Still runs real queries |

It prints each measurement as it's saved and a summary of medians per trial at the end. A
batch is never overwritten: each run of the command is a new batch. Every query uses real
credits, so try new params with `--runs 1 --local` first.

Exit codes: `0` the batch finished, `1` it failed (the traceback says why), `2` nothing was
measured (unknown experiment or param, a `.env` or connection problem, or an experiment that
isn't implemented yet), `130` cancelled with Ctrl+C (the batch is marked `CANCELLED`).

## Repository layout

```
snowbench/            Python package: runner, CLI, experiments/ (Ryan)
sql/                  account setup, results schema (the contract with the dashboards)
scripts/              helper scripts (key pairs, fake data)
tests/                tests on a fake Snowflake (pytest -q); add --snowflake for the real one
results/              local JSONL logs of each batch (git-ignored)
grafana/              dashboard JSON exports (teammates)
docs/                 report drafts and findings (teammates)
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pytest -q
```

Python 3.11+ (CI uses 3.11). That's all the offline tests need. To run against Snowflake
(done once per account, by whoever administers it):

1. **Make a key pair** for the runner: `python scripts/make_keypair.py runner`. It writes
   `keys/runner_rsa_key.p8` (the private key; git-ignored, never share it) and prints the public
   key body, one long line starting `MIIB`.
2. **Set up the account** in Snowsight, signed in as a user with ACCOUNTADMIN:
   1. Open a new SQL worksheet and set its role (top right) to **ACCOUNTADMIN**.
   2. Paste in [`sql/00_account_setup.sql`](sql/00_account_setup.sql) and replace
      `<PASTE_RUNNER_PUBLIC_KEY>` with the public key body.
   3. Optional, to browse results with the runner's role: uncomment the
      `GRANT ROLE SNOWBENCH_ROLE TO USER` line and use the name `SELECT CURRENT_USER();`
      shows. Keep the double quotes if it's lowercase.
   4. Click inside the script and press **Ctrl+Enter**. It's one statement, so that runs all
      of it, and it returns `snowbench setup done`.

   It creates the runner's role, user and control warehouse, a read-only role and user for
   Grafana, and a resource monitor that suspends everything at 100 credits. It's safe to re-run,
   and re-running it with a new key replaces the runner's key.
3. **Point the runner at the account:** copy `.env.example` to `.env` and set
   `SNOWFLAKE_ACCOUNT` to what this shows in a worksheet:
   `SELECT CURRENT_ORGANIZATION_NAME() || '-' || CURRENT_ACCOUNT_NAME();`. The other defaults
   match the setup script.
4. **Create the results tables** as the runner: `python scripts/run_sql.py sql/01_results_schema.sql`.
   It's safe to re-run, e.g. after the schema changes.
5. **Check it end to end:**

   ```bash
   pytest -v --snowflake tests/test_snowflake.py      # ctx against Snowflake
   pytest -v --snowflake tests/test_experiments.py    # every experiment: runner -> ctx -> Snowflake
   ```

   The first takes a few minutes of XS warehouse time (well under 0.1 credits). The second runs
   every trial of every experiment once; add `-k <id>` for one experiment. Test batches are
   deleted from the results tables afterwards.

If the runner can't connect:

| Error | Fix |
|---|---|
| `JWT token is invalid` | The runner user is missing, or has a different public key from `keys/runner_rsa_key.p8`. Re-run step 2 with the key from `keys/runner_rsa_key.pub`. As ACCOUNTADMIN, `DESC USER SNOWBENCH_RUNNER` shows the stored key's fingerprint (`RSA_PUBLIC_KEY_FP`) |
| `ConfigError: ...` | `.env` is missing a setting, or the key file isn't where `SNOWFLAKE_PRIVATE_KEY_FILE` says. Run from the repo root |
| `... does not exist or not authorized` in Snowsight | The worksheet's role isn't ACCOUNTADMIN, or a lowercase user name is missing its double quotes |

Never commit `.env` or private keys; `.gitignore` covers them.

CI (`.github/workflows/tests.yml`) runs `pytest -q` on every push and pull request. It needs
no Snowflake account or secrets. Tests marked `snowflake` use the real account in `.env` and
spend credits, so they only run with `pytest --snowflake`, which CI never passes.
