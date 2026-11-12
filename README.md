# Snowflake bench marks

Controlled experiments that test Snowflake's published performance claims from the
whitepaper *A Detailed View Inside Snowflake*. COMPSCI 4411A (Databases II), Western, Group 17.

A Python runner executes the experiments and writes metrics to tables in Snowflake.
Grafana reads views over those tables. Nothing on the web starts queries, so trial credits
can't be burned by accident and every measurement runs under controlled conditions.

> **Status:** project skeleton. The runner, experiments and SQL are being built incrementally.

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

## Repository layout

```
snowbench/            Python package: runner, CLI, experiments/ (Ryan)
sql/                  account setup, results schema (the contract with the dashboards)
scripts/              helper scripts (key pairs, fake data)
tests/                offline tests against a fake Snowflake (pytest -q)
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

Python 3.11+ (CI uses 3.11). Copy `.env.example` to `.env` for Snowflake settings once the
runner exists. Never commit `.env` or private keys; `.gitignore` covers them.

CI (`.github/workflows/tests.yml`) runs `pytest -q` on every push and pull request. It needs
no Snowflake account or secrets, and no test may need one.
