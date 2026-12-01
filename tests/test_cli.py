"""The CLI against the fake Snowflake: list, run, params, and every way a run can stop."""
from __future__ import annotations

import time

import pytest

from snowbench import cli
from snowbench.config import ConfigError, Settings
from snowbench.experiment import Experiment, Trial
from snowbench.experiments import available
from snowbench.experiments.scaling_tpch import ScalingTPCHExperiment

from .fakes import FakeSnowflake, make_context


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """open_context() and .env replaced, so no test can reach Snowflake."""
    f = FakeSnowflake()
    f.opened = []

    def fake_open(exp, batch_id=None, *, to_snowflake=True, results_dir="results", settings=None):
        f.opened.append({"exp": exp, "to_snowflake": to_snowflake})
        ctx = make_context(f, tmp_path, experiment_id=exp.id)
        if not to_snowflake:                          # what open_context builds for --local
            ctx.stores, ctx.tables = ctx.stores[:1], None
        return ctx

    monkeypatch.setattr(cli, "open_context", fake_open)
    monkeypatch.setattr(cli.Settings, "from_env",
                        classmethod(lambda c, env_file=".env": Settings(account="x",
                                                                        auth="externalbrowser")))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return f


def with_experiment(monkeypatch, cls):
    monkeypatch.setattr(cli, "available", lambda: {**available(), cls.id: cls})


class Broken(Experiment):
    id = "broken"
    error: BaseException = RuntimeError("boom")

    def trials(self):
        return [Trial("only", {})]

    def setup(self, ctx):
        ctx.warehouses.ensure("SNOWBENCH_WH_BROKEN", "XS")
        ctx.use_warehouse("SNOWBENCH_WH_BROKEN")

    def run(self, ctx, trial, run_number):
        raise self.error


# ---- list ------------------------------------------------------------------------------

def test_list_shows_every_experiment_without_connecting(fake, capsys):
    assert cli.main(["list"]) == 0
    out = capsys.readouterr().out
    for exp_id in available():
        assert out.count(f"{exp_id}  (") == 1
    assert "template" not in out                       # _template.py is skipped
    assert "cold_warm [cold, warm]" in out              # steps shown when not just "main"
    assert "warehouse_sizes=XS,S,M" in out              # params in the form --param takes
    assert fake.opened == []


# ---- run -------------------------------------------------------------------------------

def test_run_measures_every_trial_and_records_the_batch(fake, capsys):
    assert cli.main(["run", "columnar", "--runs", "2", "--notes", "first try"]) == 0
    batch = fake.batches["b1"]
    assert batch["status"] == "SUCCESS" and batch["runs_per_trial"] == 2
    assert batch["notes"] == "first try" and batch["is_official"] is False
    assert len(fake.runs) == 10 and fake.opened[0]["to_snowflake"] is True
    out = capsys.readouterr().out
    assert "== columnar: 5 trials x 2 runs" in out and "batch b1" in out
    assert out.count("16_cols") == 3                     # two progress lines + the summary
    assert "median exec" in out


def test_run_defaults_to_the_experiments_runs(fake):
    assert cli.main(["run", "caching"]) == 0
    assert fake.batches["b1"]["runs_per_trial"] == 3 and len(fake.runs) == 3 * 2


def test_params_reach_the_experiment(fake):
    assert cli.main(["run", "scaling_tpch", "--runs", "1",
                     "--param", "warehouse_sizes=S,M", "--param", "credits_per_hour=2,4",
                     "--param", "scale=TPCH_SF10"]) == 0
    exp = fake.opened[0]["exp"]
    assert exp.params == {"scale": "TPCH_SF10", "warehouse_sizes": ("S", "M"),
                          "credits_per_hour": (2.0, 4.0)}
    assert sorted(fake.trials) == ["scaling_tpch:m", "scaling_tpch:s"]


def test_official_marks_the_batch(fake):
    assert cli.main(["run", "caching", "--runs", "1", "--official"]) == 0
    assert fake.batches["b1"]["is_official"] is True


def test_local_writes_jsonl_only(fake, tmp_path, capsys):
    assert cli.main(["run", "caching", "--runs", "1", "--local"]) == 0
    assert fake.opened[0]["to_snowflake"] is False
    assert not fake.batches and not fake.runs and not fake.experiments
    assert (tmp_path / "b1.jsonl").exists()
    assert "results/b1.jsonl only" in capsys.readouterr().out


# ---- params ----------------------------------------------------------------------------

def test_coerce_gives_values_the_defaults_type():
    assert cli.coerce("k", "XS", " TPCH_SF10 ") == "TPCH_SF10"
    assert cli.coerce("k", 3, "5") == 5
    assert cli.coerce("k", 1.5, "2") == 2.0
    assert cli.coerce("k", False, "yes") is True and cli.coerce("k", True, "0") is False
    assert cli.coerce("k", ("XS",), "S, M") == ("S", "M")
    assert cli.coerce("k", [1.0], "2,4") == [2.0, 4.0]
    for default, text in [(3, "three"), (1.5, "x"), (False, "maybe"), ((1.0,), "1,x")]:
        with pytest.raises(ValueError, match="param k expects"):
            cli.coerce("k", default, text)


def test_parse_params_rejects_unknown_keys_and_bad_pairs():
    assert cli.parse_params(ScalingTPCHExperiment, []) == {}
    with pytest.raises(ValueError, match="no param 'size'; its params: scale, warehouse_sizes"):
        cli.parse_params(ScalingTPCHExperiment, ["size=XS"])
    with pytest.raises(ValueError, match="KEY=VALUE"):
        cli.parse_params(ScalingTPCHExperiment, ["scale"])


# ---- when a run stops ------------------------------------------------------------------

@pytest.mark.parametrize("argv, message", [
    (["run", "nope"], "no experiment 'nope'; available: caching, columnar"),
    (["run", "caching", "--param", "size=XS"], "caching has no param 'size'"),
    (["run", "caching", "--param", "scale=SF2"], "scale must be one of"),
    (["run", "caching", "--param", "scale"], "KEY=VALUE"),
    (["run", "scaling_tpch", "--param", "warehouse_sizes=XS,M"], "adjacent"),
])
def test_bad_input_stops_before_connecting(fake, capsys, argv, message):
    assert cli.main(argv) == 2
    assert message in capsys.readouterr().err
    assert fake.opened == [] and fake.log == []


@pytest.mark.parametrize("argv", [
    ["run", "caching", "--runs", "0"],
    ["run", "caching", "--official", "--local"],      # official batches go to the tables
    ["run"],
])
def test_argument_errors_exit_2(fake, argv):
    with pytest.raises(SystemExit) as info:
        cli.main(argv)
    assert info.value.code == 2 and fake.opened == []


def test_env_problems_stop_before_connecting(fake, monkeypatch, capsys):
    def no_env(cls, env_file=".env"):
        raise ConfigError("SNOWFLAKE_ACCOUNT is not set")
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(no_env))
    assert cli.main(["run", "caching"]) == 2
    assert ".env: SNOWFLAKE_ACCOUNT is not set" in capsys.readouterr().err
    assert fake.opened == []


def test_connection_failure_is_one_line_not_a_traceback(fake, monkeypatch, capsys):
    def refuse(*a, **kw):
        raise RuntimeError("JWT token is invalid")
    monkeypatch.setattr(cli, "open_context", refuse)
    assert cli.main(["run", "caching"]) == 2
    err = capsys.readouterr().err
    assert "couldn't connect to Snowflake: JWT token is invalid" in err
    assert "Traceback" not in err


def test_not_implemented_exits_2_without_a_traceback(fake, monkeypatch, capsys):
    Broken.error = NotImplementedError("broken: under group review")
    with_experiment(monkeypatch, Broken)
    assert cli.main(["run", "broken", "--runs", "1"]) == 2
    err = capsys.readouterr().err
    assert "broken isn't implemented yet" in err and "Traceback" not in err
    assert fake.batches["b1"]["status"] == "FAILED"


def test_a_failing_experiment_exits_1_with_its_traceback(fake, monkeypatch, capsys):
    Broken.error = RuntimeError("boom")
    with_experiment(monkeypatch, Broken)
    assert cli.main(["run", "broken", "--runs", "1"]) == 1
    err = capsys.readouterr().err
    assert "RuntimeError: boom" in err and "batch b1 FAILED" in err
    assert fake.batches["b1"]["status"] == "FAILED"


def test_ctrl_c_exits_130_and_cancels_the_batch(fake, monkeypatch, capsys):
    Broken.error = KeyboardInterrupt()
    with_experiment(monkeypatch, Broken)
    assert cli.main(["run", "broken", "--runs", "1"]) == 130
    assert "CANCELLED" in capsys.readouterr().err
    assert fake.batches["b1"]["status"] == "CANCELLED"


def test_failed_queries_are_flagged_in_the_summary(fake, capsys):
    fake.fail_sql = "L_PARTKEY"                      # caching's query reads it
    assert cli.main(["run", "caching", "--runs", "1"]) == 0
    out = capsys.readouterr().out
    assert "FAILED_WITH_ERROR" in out and "2 of 2 queries failed" in out
