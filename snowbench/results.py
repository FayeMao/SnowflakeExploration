"""Steps 3 and 4: the RUNS row and where it's saved.

RunRow is the contract with the Grafana side: its fields are the RUNS table's columns, and
the dashboard views are built on them. Agree any change with the dashboard owners first.

Every row is saved twice: to a local JSONL file first (step 3, written), then to the RUNS
table (step 4), so a failed Snowflake write never loses a measurement.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Protocol

from .executor import Executor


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
    # metrics (step 2)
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


class Store(Protocol):
    def save(self, row: RunRow) -> None: ...


class JsonlStore:
    """Step 3: one JSON line per row in results/<batch_id>.jsonl (git-ignored)."""

    def __init__(self, directory: str | Path = "results"):
        self.directory = Path(directory)

    def save(self, row: RunRow) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with open(self.directory / f"{row.batch_id}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(row), default=str) + "\n")


class SnowflakeStore:
    """Step 4: insert into <database>.<schema>.RUNS on the control session."""

    def __init__(self, control: Executor, database: str, schema: str):
        self.control = control
        self.table = f"{database}.{schema}.RUNS"

    def save(self, row: RunRow) -> None:
        # TODO(step 4):
        #   - needs the RUNS table first (scaffold's sql/01_results_schema.sql has one whose
        #     columns match RunRow)
        #   - INSERT INTO RUNS (<columns>) SELECT %s, %s, ..., PARSE_JSON(%s): Snowflake
        #     rejects PARSE_JSON inside VALUES, so use INSERT ... SELECT, and pass extra as
        #     json.dumps(row.extra)
        #   - build the column list from fields(RunRow) so the two can't drift apart
        raise NotImplementedError("step 4: SnowflakeStore.save")
