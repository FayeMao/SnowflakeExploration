"""Every experiment class in snowbench/experiments, checked against the template's rules and run
end to end through ctx the way the runner will run it. New experiment files are picked up
automatically; no test needs writing.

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

from .fakes import CTRL_WH, FakeSnowflake, make_context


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


def run_batch(exp: Experiment, ctx, runs: int) -> None:
    """What the runner will do with one experiment."""
    exp.setup(ctx)
    try:
        for run_number in range(1, runs + 1):
            for trial in exp.trials():
                if exp.cold_each_run:
                    ctx.warehouses.make_cold(exp.warehouse_for(trial))
                ctx.trial, ctx.run_number = trial, run_number
                exp.run(ctx, trial, run_number)
    finally:
        exp.teardown(ctx)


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
        run_batch(exp, ctx, exp.default_runs)
    except NotImplementedError:
        pytest.skip(f"{exp.id} isn't implemented yet")

    check_steps(exp, ctx.rows, exp.default_runs)

    on_control = [e.sql for e in fake.log if e.session == "bench" and e.warehouse == CTRL_WH
                  and e.sql.upper().startswith(("SELECT", "WITH"))]
    assert not on_control, f"ran on the control warehouse (use_warehouse() first): {on_control}"

    running = {n: w["state"] for n, w in fake.warehouses.items()
               if n != CTRL_WH and w["state"] != "SUSPENDED"}
    assert not running, f"teardown left warehouses running: {running}"


@pytest.mark.snowflake
def test_runs_on_snowflake(module, cls, tmp_path):
    """Every trial once on the real account. Rows go to a local JSONL file only, so test runs
    never land in the RUNS table."""
    exp = cls()
    with open_context(exp, to_snowflake=False, results_dir=tmp_path) as ctx:
        try:
            run_batch(exp, ctx, runs=1)
        except NotImplementedError:
            pytest.skip(f"{exp.id} isn't implemented yet")
        finally:
            used = ({exp.warehouse_for(t) for t in exp.trials()}
                    | {r.warehouse_name for r in ctx.rows if r.warehouse_name})
            running = {n: s for n in used if (s := ctx.warehouses.state(n)) not in ("SUSPENDED", None)}
            for name in running:                   # don't leave them burning credits
                ctx.warehouses.suspend(name)
    control_wh = ctx.warehouses.control_warehouse

    failed = [(r.trial_id, r.step, r.error_message) for r in ctx.rows if r.status != "SUCCESS"]
    assert not failed, f"queries failed: {failed}"
    check_steps(exp, ctx.rows, runs=1)
    no_history = [(r.trial_id, r.step) for r in ctx.rows if r.total_elapsed_ms is None]
    assert not no_history, f"no metrics found in query history for {no_history}"
    on_control = [(r.trial_id, r.step) for r in ctx.rows if r.warehouse_name == control_wh]
    assert not on_control, f"ran on the control warehouse (use_warehouse() first): {on_control}"
    assert not running, f"teardown left warehouses running (now suspended): {running}"
