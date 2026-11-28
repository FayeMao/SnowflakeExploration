"""The runner against the fake Snowflake: batch rows, run order, failures and teardown."""
from __future__ import annotations

import json
import time

import pytest

from snowbench import __version__
from snowbench.experiment import Experiment, Trial
from snowbench.runner import run_batch

from .fakes import FakeSnowflake, make_context

WH = "SNOWBENCH_WH_TOY"


class Toy(Experiment):
    """Two trials, one query each; `fail_on` makes one run raise."""
    id = "toy"
    name = "Toy"
    claim = "c"
    hypothesis = "h"
    default_runs = 2
    default_params = {"size": "XS"}
    error: BaseException = RuntimeError("boom")   # what the fail_on run raises

    def __init__(self, fail_on=None, **params):
        super().__init__(**params)
        self.fail_on = fail_on
        self.calls: list[str] = []

    def trials(self):
        return [Trial("a", {"n": 1}, "first"), Trial("b", {"n": 2}, "second")]

    def setup(self, ctx):
        self.calls.append("setup")
        ctx.warehouses.ensure(WH, self.params["size"])
        ctx.use_warehouse(WH)

    def run(self, ctx, trial, run_number):
        self.calls.append(f"{trial.label}{run_number}")
        if self.fail_on == (trial.label, run_number):
            raise self.error
        ctx.measure(f"SELECT HASH_AGG(X) FROM T{trial.config['n']}")

    def teardown(self, ctx):
        self.calls.append("teardown")
        ctx.warehouses.suspend(WH)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture
def fake():
    return FakeSnowflake()


@pytest.fixture
def ctx(fake, tmp_path):
    return make_context(fake, tmp_path, experiment_id="toy")


def test_writes_the_rows_runs_hang_off(fake, ctx):
    run_batch(Toy(), ctx, notes="first try")

    assert fake.experiments == {"toy": {"experiment_id": "toy", "name": "Toy", "claim": "c",
                                        "hypothesis": "h"}}
    assert fake.trials["toy:a"] == {"trial_id": "toy:a", "experiment_id": "toy", "label": "a",
                                    "sort_order": 0, "description": "first",
                                    "config": json.dumps({"n": 1})}
    assert fake.trials["toy:b"]["sort_order"] == 1
    batch = fake.batches["b1"]
    assert batch["experiment_id"] == "toy" and batch["runs_per_trial"] == 2
    assert batch["status"] == "SUCCESS" and batch["finished"]
    assert batch["is_official"] is False and batch["notes"] == "first try"
    assert json.loads(batch["params"]) == {"size": "XS"}
    assert batch["runner_version"] == __version__
    # every RUNS row joins to its trial, experiment and batch, as the dashboard views need
    assert len(fake.runs) == 4
    for r in fake.runs:
        assert r["trial_id"] in fake.trials and r["experiment_id"] in fake.experiments
        assert r["batch_id"] in fake.batches


def test_batch_is_running_until_it_finishes(fake, ctx):
    seen = []

    class Peek(Toy):
        def run(self, ctx, trial, run_number):
            seen.append(fake.batches["b1"]["status"])
            super().run(ctx, trial, run_number)

    run_batch(Peek(), ctx, runs=1)
    assert seen == ["RUNNING", "RUNNING"] and fake.batches["b1"]["status"] == "SUCCESS"


def test_runs_are_interleaved_between_setup_and_teardown(ctx):
    exp = Toy()
    rows = run_batch(exp, ctx, runs=3)
    assert exp.calls == ["setup", "a1", "b1", "a2", "b2", "a3", "b3", "teardown"]
    assert [(r.trial_id, r.run_number) for r in rows] == [
        ("toy:a", 1), ("toy:b", 1), ("toy:a", 2), ("toy:b", 2), ("toy:a", 3), ("toy:b", 3)]
    assert ctx.trial is None                      # measure() outside a run fails loudly again


def test_default_runs(ctx):
    assert len(run_batch(Toy(), ctx)) == 2 * Toy.default_runs


def test_cold_each_run_suspends_and_resumes_before_every_run(fake, ctx):
    class Cold(Toy):
        cold_each_run = True

    run_batch(Cold(), ctx, runs=2)
    control = fake.statements("control")
    assert sum(s == f"ALTER WAREHOUSE {WH} RESUME IF SUSPENDED" for s in control) == 4
    # each resume comes after a suspend, and every measured query after a resume
    log = [(e.session, e.sql) for e in fake.log]
    for i, (session, sql) in enumerate(log):
        if session == "bench" and sql.startswith("SELECT"):
            before = [s for _, s in log[:i] if s.startswith(f"ALTER WAREHOUSE {WH}")]
            assert before[-2:] == [f"ALTER WAREHOUSE {WH} SUSPEND",
                                   f"ALTER WAREHOUSE {WH} RESUME IF SUSPENDED"]
    assert fake.warehouses[WH]["state"] == "SUSPENDED"


def test_a_failing_run_fails_the_batch_and_still_tears_down(fake, ctx):
    exp = Toy(fail_on=("b", 1))
    with pytest.raises(RuntimeError, match="boom"):
        run_batch(exp, ctx)
    assert exp.calls == ["setup", "a1", "b1", "teardown"]
    assert fake.batches["b1"]["status"] == "FAILED" and fake.batches["b1"]["finished"]
    assert fake.warehouses[WH]["state"] == "SUSPENDED"
    assert len(fake.runs) == 1                    # what was measured before it is kept


def test_a_failing_setup_fails_the_batch(fake, ctx):
    class BadSetup(Toy):
        def setup(self, ctx):
            super().setup(ctx)
            raise ValueError("no such table")

    exp = BadSetup()
    with pytest.raises(ValueError):
        run_batch(exp, ctx)
    assert exp.calls == ["setup", "teardown"] and fake.batches["b1"]["status"] == "FAILED"


def test_a_failing_teardown_fails_the_batch(fake, ctx):
    class BadTeardown(Toy):
        def teardown(self, ctx):
            raise RuntimeError("could not suspend")

    with pytest.raises(RuntimeError, match="could not suspend"):
        run_batch(BadTeardown(), ctx, runs=1)
    assert fake.batches["b1"]["status"] == "FAILED"


def test_ctrl_c_cancels_the_batch(fake, ctx):
    exp = Toy(fail_on=("a", 2))
    exp.error = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        run_batch(exp, ctx)
    assert exp.calls[-1] == "teardown" and fake.batches["b1"]["status"] == "CANCELLED"


def test_not_implemented_fails_the_batch(fake, ctx):
    exp = Toy(fail_on=("a", 1))
    exp.error = NotImplementedError("toy: under group review")
    with pytest.raises(NotImplementedError):
        run_batch(exp, ctx)
    assert fake.batches["b1"]["status"] == "FAILED"


def test_bookkeeping_runs_on_the_control_session(fake, ctx):
    run_batch(Toy(), ctx, runs=1)
    for e in fake.log:
        if e.sql.upper().startswith(("MERGE", "INSERT", "UPDATE", "CREATE", "ALTER WAREHOUSE")):
            assert e.session == "control", e.sql


def test_jsonl_only_writes_no_tables(fake, ctx, tmp_path):
    ctx.stores, ctx.tables = ctx.stores[:1], None      # what to_snowflake=False builds
    rows = run_batch(Toy(), ctx, runs=1)
    assert len(rows) == 2 and (tmp_path / "b1.jsonl").exists()
    assert not fake.experiments and not fake.trials and not fake.batches and not fake.runs


@pytest.mark.parametrize("runs", [0, -1])
def test_bad_run_counts_raise_before_anything_is_written(fake, ctx, runs):
    with pytest.raises(ValueError, match="at least 1"):
        run_batch(Toy(), ctx, runs=runs)
    assert not fake.log


def test_duplicate_trial_labels_raise(fake, ctx):
    class Dup(Toy):
        def trials(self):
            return [Trial("a", {}), Trial("a", {})]

    with pytest.raises(ValueError, match="duplicate"):
        run_batch(Dup(), ctx)
    assert not fake.log
