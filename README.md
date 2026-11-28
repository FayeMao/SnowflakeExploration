# Snowflake bench marks

Controlled experiments that test Snowflake's published performance claims from the
whitepaper *A Detailed View Inside Snowflake*. COMPSCI 4411A (Databases II), Western, Group 17.

A Python runner executes the experiments and writes metrics to tables in Snowflake.
Grafana reads views over those tables. Nothing on the web starts queries, so trial credits
can't be burned by accident and every measurement runs under controlled conditions.

> **Status:** the runner, `ctx` and results schema are built and can be tested end to end
> against Snowflake. The experiments are being written; the CLI comes next.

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
source .venv/bin/activate          # Windows: .venv\Scriptsctivate
pip install -r requirements.txt
pytest -q
```

Python 3.11+ (CI uses 3.11). That's all the offline tests need. To run against Snowflake
(done once per account, by whoever administers it):

1. **Sign in** to Snowsight as a user with ACCOUNTADMIN.
2. **Make a key pair** for the runner: `python scripts/make_keypair.py runner`. It writes
   `keys/runner_rsa_key.p8` (the private key; git-ignored, never share it) and prints the public
   key.
3. **Set up the account:** paste the public key into `RSA_PUBLIC_KEY` in
   [`sql/00_account_setup.sql`](sql/00_account_setup.sql), uncomment the
   `GRANT ROLE SNOWBENCH_ROLE TO USER <your_login_name>` line with your login, and run the
   script in a Snowsight worksheet. It creates the runner's role, user and control warehouse,
   and a resource monitor that suspends everything at 100 credits. Leave the Grafana user's
   `<PASTE_GRAFANA_PUBLIC_KEY>` until the dashboards need it (`make_keypair.py grafana`).
4. **Create the results tables:** run [`sql/01_results_schema.sql`](sql/01_results_schema.sql)
   in a worksheet. It's safe to re-run.
5. **Point the runner at the account:** copy `.env.example` to `.env` and set
   `SNOWFLAKE_ACCOUNT` (Snowsight: account menu > "Connect a tool to Snowflake"). The other
   defaults match the scripts.
6. **Check it end to end:**

   ```bash
   pytest -v --snowflake tests/test_snowflake.py      # ctx against Snowflake
   pytest -v --snowflake tests/test_experiments.py    # every experiment: runner -> ctx -> Snowflake
   ```

   The first takes a few minutes of XS warehouse time (well under 0.1 credits). The second runs
   every trial of every experiment once; add `-k <id>` for one experiment. Test batches are
   deleted from the results tables afterwards.

Never commit `.env` or private keys; `.gitignore` covers them.

CI (`.github/workflows/tests.yml`) runs `pytest -q` on every push and pull request. It needs
no Snowflake account or secrets. Tests marked `snowflake` use the real account in `.env` and
spend credits, so they only run with `pytest --snowflake`, which CI never passes.
