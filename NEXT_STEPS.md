# snowbench: what's left

Status on Nov 30, 2026: the Snowflake account is set up, and the full suite passes against it
(`pytest --snowflake`: 67/67, test batches cleaned up). The setup scripts are fixed: `00` is one
statement, and `01` runs as the runner with `python scripts/run_sql.py`.

## 1. Before raising the Runner PR

- [ ] **Commit the line-ending fix.** Ten files were saved with Windows line endings (CRLF) and
      have been converted back to LF. `git status` shows them as modified; nothing else changed.
      Without this, `README.md`, `_template.py` and the experiments README show up as full
      rewrites in the PR.
- [x] **Fix `sql/00_account_setup.sql`.** The Grafana user's `'<PASTE_GRAFANA_PUBLIC_KEY>'`
      placeholder makes the script fail if no Grafana key exists yet. Create the user without a
      key, and add the key later with `ALTER USER SNOWBENCH_GRAFANA SET RSA_PUBLIC_KEY = '...'`.
- [x] **Fix `sql/01_results_schema.sql`.** Its two `GRANT ... ON FUTURE TABLES/VIEWS` lines need
      ACCOUNTADMIN, but the script runs as `SNOWBENCH_ROLE`, so it stops there. Move them to
      `00` or a separate admin script.
- [x] **Update the setup steps in the README** with what we hit:
  - [x] Snowsight's Run (or Ctrl+Enter) runs only the statement under the cursor. To run a whole
        script, select all (Ctrl+A) first, or use Run All.
  - [x] A lowercase login has to be quoted: `GRANT ROLE SNOWBENCH_ROLE TO USER "ryanchwiecko10";`.
- [ ] **Run the new `00_account_setup.sql` once** (ACCOUNTADMIN, Ctrl+Enter) to check the
      rewritten script on the real account. It should return `snowbench setup done`.
- [ ] **Confirm the resource monitor.** As ACCOUNTADMIN, `SHOW RESOURCE MONITORS;` should list
      `SNOWBENCH_MONITOR` with a quota of 100 at ACCOUNT level.
- [ ] **Raise the PR** (Runner → main). Say in the description:
  - [ ] Online tests pass against the real account.
  - [ ] There's no CLI yet. For now, batches run from Python with `open_context` + `run_batch`.
  - [ ] Teammates can check their experiment classes with `pytest -v tests/test_experiments.py`,
        with no account needed.

## 2. Team access

- [ ] **Decide how teammates run against Snowflake.** Two options:
  - Each teammate makes their own key (`python scripts/make_keypair.py runner` on their machine)
    and it's set as the runner user's second key with
    `ALTER USER SNOWBENCH_RUNNER SET RSA_PUBLIC_KEY_2 = '...'`. That allows only two keys in
    total, so with more people, give each a separate service user with `SNOWBENCH_ROLE`.
  - Or only you run batches, and teammates send you experiment code.
- [ ] **Snowsight logins for teammates** if they want to browse results:
  - [ ] create a user for each;
  - [ ] grant them `SNOWBENCH_READER` (read-only), or `SNOWBENCH_ROLE`.
- [ ] **Each teammate's `.env`:** copy `.env.example` and set `SNOWFLAKE_ACCOUNT=BWLCLAO-NU64476`.
      Never share `keys/runner_rsa_key.p8` over chat or email.

## 3. Grafana (teammates)

- [ ] `python scripts/make_keypair.py grafana`.
- [ ] As ACCOUNTADMIN: `ALTER USER SNOWBENCH_GRAFANA SET RSA_PUBLIC_KEY = '<grafana public key>';`.
- [ ] Connect Grafana's Snowflake data source as `SNOWBENCH_GRAFANA`, with role
      `SNOWBENCH_READER` and warehouse `SNOWBENCH_CTRL_WH`.
- [ ] Build panels on `V_CURRENT_SUMMARY` (the default) and `V_RUNS`.
- [ ] Optional: a fake-data generator (`scripts/make_fake_results.py`, which writes
      `sql/90_fake_results.sql`, plus `91_delete_fake_results.sql`) so dashboards can be built
      before real batches exist. The `scaffold` branch has one to port.

## 4. Runner and CLI (Ryan)

- [ ] **CLI:** `snowbench/cli.py` + `__main__.py`.
  - [ ] Commands: `python -m snowbench list` and
        `python -m snowbench run <id> [--runs N] [--param k=v] [--official] [--notes ...]`.
  - [ ] A stub's `NotImplementedError` prints "<id> is under group review and not implemented
        yet" and exits with code 2.
  - [ ] Decide whether `--dry-run` is still wanted. It needs a dry-run executor; `to_snowflake=False`
        already gives "JSONL only, no results tables".
- [ ] **`snowbench/tpch.py`:** TPC-H Q1, Q3, Q5, Q6 and Q18 with a scale whitelist, needed by
      `scaling_tpch` (and `caching`/`new_warehouse`/`resize_live`, which use a TPC-H query). The
      `scaffold` branch has it.
- [ ] **`ctx` features, built when an experiment needs them** (the brief lists them; none exist
      yet):
  - [ ] `ctx.start()` / `ctx.finish()`: async submit, then collect. Needed by `resize_live`.
  - [ ] `ctx.record()`: save a measurement that isn't a query (e.g. resize time). Needed by
        `new_warehouse` and `resize_live`.
  - [ ] `ctx.warehouses.resize(name, size, wait=)`: needed by `resize_live`.
  - [ ] `ctx.bench_schema` (`SNOWBENCH.BENCH`) for tables an experiment builds itself. Needed by
        `pruning`; something has to create that schema.
  - [ ] `ctx.sleep()`, plus `warmup_runs` and `order = "grouped"` on `Experiment`.

## 5. Experiments (teammates write, Ryan reviews)

Each goes in `snowbench/experiments/<id>.py`, copied from `_template.py`.
`pytest -v tests/test_experiments.py` checks it offline, and
`pytest -v --snowflake tests/test_experiments.py -k <id>` checks it on the account.

- [ ] `columnar`: the reference implementation (the `scaffold` branch has one to port)
- [ ] `caching`
- [ ] `pruning`
- [ ] `scaling_tpch`
- [ ] `new_warehouse`
- [ ] `resize_live`

## 6. Running the real batches

- [ ] Check each experiment's cost first: one `--snowflake` test run, then look at
      `ESTIMATED_CREDITS`.
- [ ] Run each experiment's official batch (`is_official=True`). The dashboards show the newest
      official batch per experiment.
- [ ] Keep an eye on the credit budget: the monitor notifies at 50% and 80% and suspends at 100
      credits.

## 7. Small cleanups

- [ ] Delete the leftover `bench/` package (two empty `__init__.py` files from `main`).
- [x] Delete `sql/.gitkeep` and `scripts/.gitkeep` now that both folders have files.
- [ ] Optional: recreate `.venv` on Python 3.11 to match CI and the README (it's 3.10 now).
