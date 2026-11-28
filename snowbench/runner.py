"""The runner: one batch of one experiment, driven through ctx.

    with open_context(exp) as ctx:
        run_batch(exp, ctx, runs=3)

It writes the EXPERIMENTS, TRIALS and BATCHES rows the RUNS rows hang off, calls setup(),
every trial's run() in order, then teardown() even if a run failed, and closes the batch as
SUCCESS, FAILED or CANCELLED. The experiment only says what SQL to run; ctx measures it.
"""
from __future__ import annotations

import logging
import subprocess

from . import __version__
from .context import RunContext
from .experiment import Experiment
from .results import RunRow

log = logging.getLogger(__name__)


def run_batch(exp: Experiment, ctx: RunContext, runs: int | None = None, *,
              is_official: bool = False, notes: str | None = None) -> list[RunRow]:
    """Run every trial `runs` times (default: exp.default_runs) and return the rows saved.
    An exception from the experiment marks the batch FAILED and is re-raised."""
    runs = exp.default_runs if runs is None else runs
    if runs < 1:
        raise ValueError(f"runs must be at least 1, got {runs}")
    trials = exp.trials()
    labels = [t.label for t in trials]
    if len(set(labels)) != len(labels):
        raise ValueError(f"{exp.id}: duplicate trial labels {labels}")

    if ctx.tables:
        ctx.tables.save_experiment(exp, trials)
        ctx.tables.start_batch(ctx.batch_id, exp, runs, is_official=is_official, notes=notes,
                               git_sha=_git_sha(), runner_version=__version__)
    log.info("%s: batch %s, %d trials x %d runs", exp.id, ctx.batch_id, len(trials), runs)

    status = "FAILED"
    try:
        try:
            exp.setup(ctx)
            # Interleaved (run 1 of every trial, then run 2...) so drift over the batch, like
            # other tenants or time of day, spreads across trials instead of landing on one.
            for run_number in range(1, runs + 1):
                for trial in trials:
                    if exp.cold_each_run:
                        ctx.warehouses.make_cold(exp.warehouse_for(trial))
                    ctx.trial, ctx.run_number = trial, run_number
                    exp.run(ctx, trial, run_number)
        finally:
            # Leaves no warehouse running, whatever happened above. A teardown that fails
            # fails the batch: something may still be burning credits.
            exp.teardown(ctx)
        status = "SUCCESS"
    except KeyboardInterrupt:
        status = "CANCELLED"
        raise
    finally:
        ctx.trial = None
        if ctx.tables:
            ctx.tables.finish_batch(ctx.batch_id, status)
        log.info("%s: batch %s %s, %d rows", exp.id, ctx.batch_id, status, len(ctx.rows))
    return ctx.rows


def _git_sha() -> str | None:
    """The commit the batch ran from, so results can be traced back to the code."""
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None
