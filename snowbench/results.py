"""The RUNS row and where it's saved, plus the EXPERIMENTS, TRIALS and BATCHES rows around it.

RunRow is the contract with the Grafana side: its fields are the RUNS table's columns, and
the dashboard views are built on them. Agree any change with the dashboard owners first.

Every row is saved twice: to a local JSONL file first, then to the RUNS table, so a failed
Snowflake write never loses a measurement.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .executor import Executor

if TYPE_CHECKING:
    from .experiment import Experiment, Trial


@dataclass
class RunRow:
    # identity: set by ctx from the runner's state
    batch_id: str
    experiment_id: str
    trial_id: str                    # "<experiment_id>:<label>", e.g. "columnar:04_cols"
    run_number: int
    step: str = "main"
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    # the query
    query_id: str | None = None
    status: str | None = None        # SUCCESS | FAILED_WITH_ERROR | CLIENT_ERROR ...
    error_message: str | None = None
    warehouse_name: str | None = None
    warehouse_size: str | None = None
    warehouse_type: str | None = None
    # metrics
    started_at: Any = None
    ended_at: Any = None
    total_elapsed_ms: float | None = None
    compilation_ms: float | None = None
    execution_ms: float | None = None          # the main runtime number
    queued_provisioning_ms: float | None = None
    queued_overload_ms: float | None = None
    bytes_scanned: float | None = None
    rows_produced: float | None = None
    partitions_scanned: float | None = None
    partitions_total: float | None = None
    pct_scanned_from_cache: float | None = None  # 0-100
    bytes_spilled_local: float | None = None
    bytes_spilled_remote: float | None = None
    estimated_credits: float | None = None
    client_wall_ms: float | None = None          # seen from Python, includes network
    extra: dict[str, Any] = field(default_factory=dict)

    def update(self, values: dict[str, Any]) -> None:
        names = {f.name for f in fields(self)}
        unknown = set(values) - names
        if unknown:
            raise KeyError(f"RunRow has no fields {sorted(unknown)}")
        for k, v in values.items():
            setattr(self, k, v)


def _plain(value: Any) -> Any:
    """Values Snowflake hands back (Decimal, datetime) as plain JSON/SQL-friendly ones."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    try:
        return float(value)       # Decimal
    except (TypeError, ValueError):
        return str(value)


def to_json(obj: Any) -> str:
    return json.dumps(obj, default=_plain)


class Store(Protocol):
    def save(self, row: RunRow) -> None: ...


class JsonlStore:
    """One JSON line per row in results/<batch_id>.jsonl (git-ignored)."""

    def __init__(self, directory: str | Path = "results"):
        self.directory = Path(directory)

    def save(self, row: RunRow) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with open(self.directory / f"{row.batch_id}.jsonl", "a", encoding="utf-8") as f:
            f.write(to_json(asdict(row)) + "\n")


class SnowflakeStore:
    """Insert into <database>.<schema>.RUNS on the control session."""

    def __init__(self, control: Executor, database: str, schema: str):
        self.control = control
        self.table = f"{database}.{schema}.RUNS"
        # Built from RunRow, so the two can't drift apart. RECORDED_AT fills itself in.
        self.columns = [f.name for f in fields(RunRow)]
        placeholders = ", ".join("PARSE_JSON(%s)" if c == "extra" else "%s" for c in self.columns)
        # INSERT ... SELECT because Snowflake rejects PARSE_JSON inside VALUES.
        self.sql = f"INSERT INTO {self.table} ({', '.join(self.columns)}) SELECT {placeholders}"

    def save(self, row: RunRow) -> None:
        values = asdict(row)
        self.control.execute(self.sql, tuple(
            to_json(values[c]) if c == "extra" else _sql_value(values[c]) for c in self.columns))


def _sql_value(value: Any) -> Any:
    # datetimes bind as they are (the connector keeps their time zone); the rest go plain.
    return value if isinstance(value, (datetime, date)) else _plain(value)


class ResultTables:
    """The EXPERIMENTS, TRIALS and BATCHES rows, written by the runner on the control session.

    The dashboard views inner-join RUNS to all three, so a RUNS row without them never shows
    up. VARIANT values are parsed in a SELECT: Snowflake rejects PARSE_JSON inside VALUES, and
    MERGE's INSERT branch only takes VALUES, so the JSON goes in the USING subquery."""

    def __init__(self, control: Executor, database: str, schema: str):
        self.control = control
        self.schema = f"{database}.{schema}"

    def save_experiment(self, experiment: Experiment, trials: list[Trial]) -> None:
        """Insert or update the experiment and every trial; reruns keep them current."""
        self.control.execute(
            f"MERGE INTO {self.schema}.EXPERIMENTS t "
            "USING (SELECT %s AS EXPERIMENT_ID, %s AS NAME, %s AS CLAIM, %s AS HYPOTHESIS) s "
            "ON t.EXPERIMENT_ID = s.EXPERIMENT_ID "
            "WHEN MATCHED THEN UPDATE SET NAME = s.NAME, CLAIM = s.CLAIM, "
            "HYPOTHESIS = s.HYPOTHESIS, UPDATED_AT = CURRENT_TIMESTAMP() "
            "WHEN NOT MATCHED THEN INSERT (EXPERIMENT_ID, NAME, CLAIM, HYPOTHESIS) "
            "VALUES (s.EXPERIMENT_ID, s.NAME, s.CLAIM, s.HYPOTHESIS)",
            (experiment.id, experiment.name, experiment.claim, experiment.hypothesis))
        for sort_order, trial in enumerate(trials):
            self.control.execute(
                f"MERGE INTO {self.schema}.TRIALS t "
                "USING (SELECT %s AS TRIAL_ID, %s AS EXPERIMENT_ID, %s AS LABEL, "
                "%s AS SORT_ORDER, %s AS DESCRIPTION, PARSE_JSON(%s) AS CONFIG) s "
                "ON t.TRIAL_ID = s.TRIAL_ID "
                "WHEN MATCHED THEN UPDATE SET LABEL = s.LABEL, SORT_ORDER = s.SORT_ORDER, "
                "DESCRIPTION = s.DESCRIPTION, CONFIG = s.CONFIG, UPDATED_AT = CURRENT_TIMESTAMP() "
                "WHEN NOT MATCHED THEN INSERT "
                "(TRIAL_ID, EXPERIMENT_ID, LABEL, SORT_ORDER, DESCRIPTION, CONFIG) "
                "VALUES (s.TRIAL_ID, s.EXPERIMENT_ID, s.LABEL, s.SORT_ORDER, s.DESCRIPTION, s.CONFIG)",
                (f"{experiment.id}:{trial.label}", experiment.id, trial.label, sort_order,
                 trial.description, to_json(trial.config)))

    def start_batch(self, batch_id: str, experiment: Experiment, runs_per_trial: int, *,
                    is_official: bool = False, notes: str | None = None,
                    git_sha: str | None = None, runner_version: str | None = None) -> None:
        self.control.execute(
            f"INSERT INTO {self.schema}.BATCHES (BATCH_ID, EXPERIMENT_ID, STATUS, RUNS_PER_TRIAL, "
            "IS_OFFICIAL, PARAMS, GIT_SHA, NOTES, RUNNER_VERSION, STARTED_AT) "
            "SELECT %s, %s, %s, %s, %s, PARSE_JSON(%s), %s, %s, %s, CURRENT_TIMESTAMP()",
            (batch_id, experiment.id, "RUNNING", runs_per_trial, is_official,
             to_json(experiment.params), git_sha, notes, runner_version))

    def finish_batch(self, batch_id: str, status: str) -> None:
        self.control.execute(
            f"UPDATE {self.schema}.BATCHES SET STATUS = %s, FINISHED_AT = CURRENT_TIMESTAMP() "
            "WHERE BATCH_ID = %s", (status, batch_id))
