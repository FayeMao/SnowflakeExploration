"""Command line: list the experiments and run a batch.

    python -m snowbench list
    python -m snowbench run <id> [--runs N] [--param key=value ...] [--official] [--notes TEXT]
    python -m snowbench run <id> --local        # results/<batch>.jsonl only, no results tables

Exit codes: 0 the batch finished; 1 it failed (the traceback says why); 2 nothing was measured
(unknown experiment or param, a .env or connection problem, or an experiment that isn't
implemented yet); 130 cancelled with Ctrl+C.
"""
from __future__ import annotations

import argparse
import logging
import statistics
import sys
import traceback
from typing import Any

from .config import ConfigError, Settings
from .context import open_context
from .experiment import Experiment
from .experiments import available
from .results import RunRow
from .runner import run_batch

TRUE, FALSE = ("true", "yes", "1"), ("false", "no", "0")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # The connector logs a lot at INFO; keep warnings (e.g. metrics that didn't arrive).
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    return args.command(args)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m snowbench",
                                description="Run snowbench experiments against Snowflake.")
    sub = p.add_subparsers(required=True, metavar="command")

    ls = sub.add_parser("list", help="show every experiment, its trials and default params")
    ls.set_defaults(command=_list)

    run = sub.add_parser("run", help="run one batch of an experiment",
                         description="Run every trial of an experiment --runs times, as one batch.")
    run.add_argument("experiment", help="experiment id, e.g. caching (see: list)")
    run.add_argument("--runs", type=_positive_int, help="runs per trial (default: the experiment's)")
    run.add_argument("--param", action="append", default=[], metavar="KEY=VALUE",
                     help="override a default param; repeatable. Lists are comma-separated, "
                          "e.g. --param warehouse_sizes=XS,S,M")
    run.add_argument("--notes", help="saved with the batch, e.g. why it was run")
    where = run.add_mutually_exclusive_group()
    where.add_argument("--official", action="store_true",
                       help="mark the batch as the one the report uses")
    where.add_argument("--local", action="store_true",
                       help="save to results/<batch>.jsonl only, not the results tables")
    run.add_argument("--results-dir", default="results", help=argparse.SUPPRESS)
    run.set_defaults(command=_run)
    return p


# ---- list ----------------------------------------------------------------------------

def _list(args: argparse.Namespace) -> int:
    for exp_id, cls in available().items():
        exp = cls()
        print(f"{exp_id}  ({exp.name})")
        print(f"  claim:  {exp.claim}")
        try:
            trials = ", ".join(t.label + ("" if t.steps == ("main",) else
                                          f" [{', '.join(t.steps)}]") for t in exp.trials())
        except ValueError as exc:
            trials = f"(invalid default params: {exc})"
        print(f"  trials: {trials}")
        print(f"  params: {_show_params(exp.params) or '(none)'}")
        print(f"  runs:   {exp.default_runs} per trial"
              + (", cold start before each run" if exp.cold_each_run else ""))
        print()
    return 0


def _show_params(params: dict[str, Any]) -> str:
    return "  ".join(f"{k}={_show(v)}" for k, v in params.items())


def _show(value: Any) -> str:
    # In the form --param takes, so a value can be copied straight into a command.
    return ",".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value)


# ---- run -----------------------------------------------------------------------------

def _run(args: argparse.Namespace) -> int:
    experiments = available()
    cls = experiments.get(args.experiment)
    if cls is None:
        return _fail(f"no experiment {args.experiment!r}; available: {', '.join(experiments)}")
    # Everything that can be checked without Snowflake is checked before connecting.
    try:
        exp = cls(**parse_params(cls, args.param))
        trials = exp.trials()
    except ValueError as exc:
        return _fail(str(exc))
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        return _fail(f".env: {exc}")
    runs = args.runs or exp.default_runs

    try:
        ctx = open_context(exp, to_snowflake=not args.local, results_dir=args.results_dir,
                           settings=settings)
    except Exception as exc:     # bad key or account, no network: the connector's own errors
        return _fail(f"couldn't connect to Snowflake: {exc}\n"
                     "See 'If the runner can't connect' in the README.")
    with ctx:
        ctx.stores.append(_Progress())
        saved = (f"results/{ctx.batch_id}.jsonl only" if args.local
                 else f"the results tables (and results/{ctx.batch_id}.jsonl)")
        print(f"== {exp.id}: {_n(len(trials), 'trial')} x {_n(runs, 'run')}, "
              f"params {_show_params(exp.params)}")
        print(f"   batch {ctx.batch_id}{' (official)' if args.official else ''}, saving to {saved}")
        try:
            rows = run_batch(exp, ctx, runs, is_official=args.official, notes=args.notes)
        except NotImplementedError as exc:
            return _fail(f"{exp.id} isn't implemented yet ({exc})")
        except KeyboardInterrupt:
            return _fail(f"cancelled; batch {ctx.batch_id} is marked CANCELLED", code=130)
        except Exception:
            traceback.print_exc()
            return _fail(f"batch {ctx.batch_id} FAILED; rows measured before the error are kept",
                         code=1)
    _summary([t.label for t in trials], rows)
    return 0


def parse_params(cls: type[Experiment], pairs: list[str]) -> dict[str, Any]:
    """["scale=TPCH_SF10", ...] -> {"scale": "TPCH_SF10"}, each value converted to the type
    of the experiment's default for that key."""
    params: dict[str, Any] = {}
    for pair in pairs:
        key, sep, text = pair.partition("=")
        key = key.strip()
        if not sep or not key:
            raise ValueError(f"--param expects KEY=VALUE, got {pair!r}")
        if key not in cls.default_params:
            valid = ", ".join(cls.default_params) or "none"
            raise ValueError(f"{cls.id} has no param {key!r}; its params: {valid}")
        params[key] = coerce(key, cls.default_params[key], text)
    return params


def coerce(key: str, default: Any, text: str) -> Any:
    """Convert a --param value to the type of the default: bool, int, float, str, or a
    list/tuple of those (comma-separated)."""
    text = text.strip()
    if isinstance(default, (list, tuple)):
        item = default[0] if default else ""
        items = [coerce(key, item, part) for part in text.split(",") if part.strip()]
        return type(default)(items)
    if isinstance(default, bool):            # before int: bool is a kind of int
        if text.lower() in TRUE:
            return True
        if text.lower() in FALSE:
            return False
    elif isinstance(default, (int, float)):
        try:
            return type(default)(text)
        except ValueError:
            pass
    else:
        return text
    raise ValueError(f"param {key} expects {type(default).__name__}, got {text!r}")


class _Progress:
    """A store that prints each row as ctx saves it."""

    def save(self, row: RunRow) -> None:
        label = row.trial_id.split(":", 1)[1]
        status = "" if row.status == "SUCCESS" else f"  {row.status}: {row.error_message}"
        print(f"   {label:<20} run {row.run_number:<3} {row.step:<12} "
              f"exec {_ms(row.execution_ms):>9}  scanned {_mb(row.bytes_scanned):>10}  "
              f"cache {_pct(row.pct_scanned_from_cache):>5}{status}", flush=True)


def _summary(labels: list[str], rows: list[RunRow]) -> None:
    """Medians per trial and step, in trial order."""
    groups: dict[tuple[str, str], list[RunRow]] = {}
    for r in rows:
        groups.setdefault((r.trial_id.split(":", 1)[1], r.step), []).append(r)
    print(f"\n   {'trial':<20} {'step':<12} {'runs':>4} {'failed':>6}  {'median exec':>11}  "
          f"{'scanned':>10}  {'cache':>5}")
    for (label, step), group in sorted(groups.items(), key=lambda g: labels.index(g[0][0])):
        ok = [r for r in group if r.status == "SUCCESS"]
        print(f"   {label:<20} {step:<12} {len(group):>4} {len(group) - len(ok):>6}  "
              f"{_ms(_median(r.execution_ms for r in ok)):>11}  "
              f"{_mb(_median(r.bytes_scanned for r in ok)):>10}  "
              f"{_pct(_median(r.pct_scanned_from_cache for r in ok)):>5}")
    failed = sum(r.status != "SUCCESS" for r in rows)
    if failed:
        print(f"\n   {failed} of {len(rows)} queries failed; their error_message says why")


def _median(values) -> float | None:
    present = [float(v) for v in values if v is not None]
    return statistics.median(present) if present else None


def _ms(v: Any) -> str:
    return "-" if v is None else f"{float(v):,.0f} ms"


def _mb(v: Any) -> str:
    return "-" if v is None else f"{float(v) / 1e6:,.1f} MB"


def _pct(v: Any) -> str:
    return "-" if v is None else f"{float(v):.0f}%"


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _positive_int(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


def _fail(message: str, code: int = 2) -> int:
    print(f"snowbench: {message}", file=sys.stderr)
    return code
