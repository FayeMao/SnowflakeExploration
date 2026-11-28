"""Every experiment class in snowbench/experiments, checked against the template's rules and run
end to end through the runner and ctx. New experiment files are picked up automatically; no
test needs writing.

  pytest -v tests/test_experiments.py                  on the fake Snowflake (CI runs this)
  pytest -v --snowflake tests/test_experiments.py      also on the real account in .env:
                                                       every trial once, so it spends credits
  pytest -v --snowflake tests/test_experiments.py -k caching     just one experiment
"""
from __future__ import annotations

import ast
import importlib
import inspect
import json
import pkgutil

import pytest

import snowbench.experiments
from snowbench.context import open_context
from snowbench.experiment import Experiment
from snowbench.runner import run_batch

from .fakes import CTRL_WH, FakeSnowflake, make_context
from .online import PYTEST_NOTE, delete_test_batches, one, require_results_schema, rows


def _discover():
    found = []
    for info in pkgutil.iter_modules(snowbench.experiments.__path__):
        module = importlib.import_module(f"snowbench.experiments.{info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if (issubclass(cls, Experiment) and cls.__module__ == module.__name__
                    and not inspect.isabstract(cls)):
                found.append(pytest.param(module, cls, id=info.name))
    return found


pytestmark = pytest.mark.parametrize("module, cls", _discover())


def check_steps(exp: Experiment, rows, runs: int) -> None:
    for trial in exp.trials():
        for run_number in range(1, runs + 1):
            steps = sorted(r.step for r in rows if r.run_number == run_number
                           and r.trial_id == f"{exp.id}:{trial.label}")
            assert steps == sorted(trial.steps), (
                f"{trial.label} run {run_number} measured steps {steps}; each of the trial's "
                f"steps {list(trial.steps)} should be measured once per run")


def test_identity(module, cls):
    exp = cls()                                   # must work with default_params alone
    file = module.__name__.rsplit(".", 1)[1]
    assert exp.id == file.lstrip("_"), f"id {exp.id!r} must match the file name {file}.py"
    assert exp.id.isidentifier() and exp.id == exp.id.lower(), "id must be lowercase snake_case"
    if not file.startswith("_"):                  # the template keeps its TODOs
        for attr in ("name", "claim", "hypothesis"):
            value = getattr(exp, attr)
            assert value and "TODO" not in value, f"fill in {attr}"
    assert exp.default_runs >= 1


def test_trials(module, cls):
    trials = cls().trials()
    assert trials, "trials() returned nothing"
    labels = [t.label for t in trials]
    assert len(set(labels)) == len(labels), f"trial labels must be unique: {labels}"
    for t in trials:
        assert t.label and t.label == t.label.lower() and not any(
            c.isspace() or c == ":" for c in t.label), f"label {t.label!r}: lowercase, no spaces or ':'"
        assert t.steps and len(set(t.steps)) == len(t.steps), f"{t.label}: steps {t.steps}"
        try:
            json.dumps(t.config)                  # saved as JSON with the trial
        except TypeError as exc:
            pytest.fail(f"{t.label}: config must be plain JSON values ({exc})")


def test_talks_to_snowflake_only_through_ctx(module, cls):
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        assert not any(n.split(".")[0] == "snowflake" for n in names), \
            "don't import the Snowflake connector; use ctx"


def test_runs_end_to_end_through_ctx(module, cls, tmp_path):
    fake, exp = FakeSnowflake(), cls()
    ctx = make_context(fake, tmp_path, experiment_id=exp.id)
    try:
        run_batch(exp, ctx)
    except NotImplementedError:
        pytest.skip(f"{exp.id} isn't implemented yet")

    assert fake.batches["b1"]["status"] == "SUCCESS"
    check_steps(exp, ctx.rows, exp.default_runs)

    on_control = [e.sql for e in fake.log if e.session == "bench" and e.warehouse == CTRL_WH
                  and e.sql.upper().startswith(("SELECT", "WITH"))]
    assert not on_control, f"ran on the control warehouse (use_warehouse() first): {on_control}"

    running = {n: w["state"] for n, w in fake.warehouses.items()
               if n != CTRL_WH and w["state"] != "SUSPENDED"}
    assert not running, f"teardown left warehouses running: {running}"


@pytest.mark.snowflake
def test_runs_on_snowflake(module, cls, tmp_path, settings):
    """Every trial once on the real account: through the runner and ctx, into the results
    tables, and back out through the dashboard views. The test batch is deleted afterwards."""
    exp = cls()
    schema = f"{settings.database}.{settings.schema}"
    with open_context(exp, settings=settings, results_dir=tmp_path) as ctx:
        control = ctx.control
        require_results_schema(control, settings)
        delete_test_batches(control, settings, exp.id)    # left by an interrupted run
        try:
            try:
                run_batch(exp, ctx, runs=1, notes=PYTEST_NOTE)
            except NotImplementedError:
                pytest.skip(f"{exp.id} isn't implemented yet")
            finally:
                used = ({exp.warehouse_for(t) for t in exp.trials()}
                        | {r.warehouse_name for r in ctx.rows if r.warehouse_name})
                running = {n: s for n in used
                           if (s := ctx.warehouses.state(n)) not in ("SUSPENDED", None)}
                for name in running:               # don't leave them burning credits
                    ctx.warehouses.suspend(name)

            batch = one(control, f"SELECT * FROM {schema}.BATCHES WHERE BATCH_ID = %s",
                        (ctx.batch_id,))
            experiment = one(control, f"SELECT * FROM {schema}.EXPERIMENTS "
                                      "WHERE EXPERIMENT_ID = %s", (exp.id,))
            trials = rows(control, f"SELECT * FROM {schema}.TRIALS WHERE EXPERIMENT_ID = %s",
                          (exp.id,))
            v_runs = rows(control, f"SELECT * FROM {schema}.V_RUNS WHERE BATCH_ID = %s",
                          (ctx.batch_id,))
            summary = rows(control, f"SELECT * FROM {schema}.V_TRIAL_SUMMARY "
                                    "WHERE BATCH_ID = %s", (ctx.batch_id,))
        finally:
            delete_test_batches(control, settings, exp.id)
    control_wh = ctx.warehouses.control_warehouse

    # what ctx measured
    failed = [(r.trial_id, r.step, r.error_message) for r in ctx.rows if r.status != "SUCCESS"]
    assert not failed, f"queries failed: {failed}"
    check_steps(exp, ctx.rows, runs=1)
    no_history = [(r.trial_id, r.step) for r in ctx.rows if r.total_elapsed_ms is None]
    assert not no_history, f"no metrics found in query history for {no_history}"
    on_control = [(r.trial_id, r.step) for r in ctx.rows if r.warehouse_name == control_wh]
    assert not on_control, f"ran on the control warehouse (use_warehouse() first): {on_control}"
    assert not running, f"teardown left warehouses running (now suspended): {running}"

    # what the runner wrote around the runs
    assert batch["STATUS"] == "SUCCESS" and batch["FINISHED_AT"] is not None
    assert batch["RUNS_PER_TRIAL"] == 1 and json.loads(batch["PARAMS"]) == json.loads(
        json.dumps(exp.params))
    assert experiment["NAME"] == exp.name and experiment["CLAIM"] == exp.claim
    assert {t["LABEL"]: (t["SORT_ORDER"], json.loads(t["CONFIG"])) for t in trials} == {
        t.label: (i, json.loads(json.dumps(t.config))) for i, t in enumerate(exp.trials())}

    # what Grafana will see: every run joined to its trial, experiment and batch
    assert {r["RUN_ID"] for r in v_runs} == {r.run_id for r in ctx.rows}, (
        "runs missing from V_RUNS: their TRIALS, EXPERIMENTS or BATCHES row is missing")
    assert all(r["EXECUTION_MS"] is not None for r in v_runs)
    assert sorted((s["TRIAL_LABEL"], s["STEP"], s["N_RUNS"], s["N_FAILED"]) for s in summary) ==         sorted((t.label, step, 1, 0) for t in exp.trials() for step in t.steps)
