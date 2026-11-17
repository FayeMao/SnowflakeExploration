"""Base class for experiments. To write one, copy snowbench/experiments/_template.py.

Experiment  one Snowflake claim under test           caching
Trial       one configuration being compared         caching:warm
Batch       one invocation of `snowbench run <id>`   caching-20261120T140000Z-a1b2c3
Run         one measurement (one query, one rep)     run 2 of caching:warm
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class Trial:
    label: str                          # short, unique within the experiment, shown on charts
    config: dict[str, Any]              # everything that differs between trials
    description: str = ""
    steps: tuple[str, ...] = ("main",)  # step names one run of this trial records


class Experiment(ABC):
    id: str = ""
    name: str = ""
    claim: str = ""
    hypothesis: str = ""

    default_runs: int = 3
    cold_each_run: bool = False      # start every run with the bench warehouse's cache empty
    result_cache: bool = False       # Snowflake's 24h result cache; almost always OFF

    #: settings the trials depend on; unknown keys raise
    default_params: dict[str, Any] = {}

    def __init__(self, **params: Any):
        unknown = set(params) - set(self.default_params)
        if unknown:
            raise ValueError(f"{self.id}: unknown params {sorted(unknown)}; "
                             f"valid: {sorted(self.default_params)}")
        self.params = {**self.default_params, **params}

    @abstractmethod
    def trials(self) -> list[Trial]: ...

    @abstractmethod
    def run(self, ctx: Any, trial: Trial, run_number: int) -> None:
        """Execute one repetition of one trial. ctx is passed in by the runner."""

    def warehouse_for(self, trial: Trial | None) -> str:
        """Bench warehouse a trial runs on."""
        return f"SNOWBENCH_WH_{self.id.upper()}"

    def setup(self, ctx: Any) -> None:
        """Once per batch, before any trial (create warehouses, tables...)."""

    def teardown(self, ctx: Any) -> None:
        """Once per batch, after all trials, even on failure. Suspend what you started."""
