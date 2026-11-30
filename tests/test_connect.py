"""Settings, the real executor (on a fake connection) and open_context. Nothing connects."""
from __future__ import annotations

import re

import pytest
import snowflake.connector
from snowflake.connector import DictCursor
from snowflake.connector.errors import ProgrammingError

import snowbench.context
from snowbench.config import ConfigError, Settings
from snowbench.context import RunContext, open_context
from snowbench.executor import QueryError, SnowflakeExecutor, connect
from snowbench.experiments._template import TemplateExperiment
from snowbench.results import JsonlStore, SnowflakeStore

from .fakes import FakeSnowflake

ENV = ("SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_ROLE", "SNOWFLAKE_AUTH",
       "SNOWFLAKE_PRIVATE_KEY_FILE", "SNOWFLAKE_PRIVATE_KEY_PASSWORD", "SNOWFLAKE_TOKEN",
       "SNOWBENCH_DATABASE", "SNOWBENCH_SCHEMA", "SNOWBENCH_CONTROL_WAREHOUSE")


@pytest.fixture
def env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "ORG-ACCT")
    return monkeypatch


# ---- settings --------------------------------------------------------------------------

def test_keypair_settings(env, tmp_path):
    key = tmp_path / "runner.p8"
    key.write_text("not a real key")
    env.setenv("SNOWFLAKE_PRIVATE_KEY_FILE", str(key))
    env.setenv("SNOWFLAKE_PRIVATE_KEY_PASSWORD", "pw")
    kw = Settings.from_env(None).connect_kwargs("SNOWBENCH_CTRL_WH")
    assert kw == dict(account="ORG-ACCT", user="SNOWBENCH_RUNNER", role="SNOWBENCH_ROLE",
                      database="SNOWBENCH", schema="RESULTS", application="snowbench",
                      warehouse="SNOWBENCH_CTRL_WH", private_key_file=str(key),
                      private_key_file_pwd="pw")


def test_pat_and_browser_settings(env):
    env.setenv("SNOWFLAKE_AUTH", "PAT")
    env.setenv("SNOWFLAKE_TOKEN", "tok")
    kw = Settings.from_env(None).connect_kwargs()
    assert kw["authenticator"] == "PROGRAMMATIC_ACCESS_TOKEN" and kw["token"] == "tok"
    assert "warehouse" not in kw
    env.setenv("SNOWFLAKE_AUTH", "externalbrowser")
    assert Settings.from_env(None).connect_kwargs()["authenticator"] == "externalbrowser"


@pytest.mark.parametrize("setting, value, message", [
    ("SNOWFLAKE_ACCOUNT", "", "SNOWFLAKE_ACCOUNT"),
    ("SNOWFLAKE_AUTH", "password", "unknown SNOWFLAKE_AUTH"),
    ("SNOWFLAKE_PRIVATE_KEY_FILE", "", "needs SNOWFLAKE_PRIVATE_KEY_FILE"),
    ("SNOWFLAKE_PRIVATE_KEY_FILE", "./keys/missing.p8", "not found"),
])
def test_bad_settings_say_what_is_wrong(env, setting, value, message):
    env.setenv(setting, value)
    with pytest.raises(ConfigError, match=re.escape(message)):
        Settings.from_env(None)


def test_pat_needs_a_token(env):
    env.setenv("SNOWFLAKE_AUTH", "pat")
    with pytest.raises(ConfigError, match="SNOWFLAKE_TOKEN"):
        Settings.from_env(None)


# ---- SnowflakeExecutor on a fake connection --------------------------------------------

class FakeCursor:
    def __init__(self, rows=None, error=None):
        self.rows, self.error = rows or [], error
        self.description = [("X",)]
        self.sfqid = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.sql, self.params = sql, params
        if self.error:
            raise self.error
        self.sfqid = "q-1"

    def fetchall(self):
        return self.rows


class FakeConn:
    def __init__(self, cursor):
        self._cursor, self.closed = cursor, False

    def cursor(self, cursor_class=None):
        self.cursor_class = cursor_class
        return self._cursor

    def close(self):
        self.closed = True


def test_execute_returns_rows_as_dicts():
    conn = FakeConn(FakeCursor(rows=[{"X": 1}]))
    res = SnowflakeExecutor(conn, "control").execute("SELECT %s AS X", (1,))
    assert (res.query_id, res.rows) == ("q-1", [{"X": 1}])
    assert conn.cursor_class is DictCursor and conn._cursor.params == (1,)


def test_execute_without_fetch_returns_no_rows():
    res = SnowflakeExecutor(FakeConn(FakeCursor(rows=[{"X": 1}])), "bench").execute(
        "SELECT 1", fetch=False)
    assert (res.query_id, res.rows) == ("q-1", [])


def test_snowflake_errors_become_query_errors_with_the_query_id():
    error = ProgrammingError(msg="invalid identifier 'NOPE'", errno=904, sqlstate="42000",
                             sfqid="q-9")
    with pytest.raises(QueryError, match="invalid identifier") as info:
        SnowflakeExecutor(FakeConn(FakeCursor(error=error)), "bench").execute("SELECT NOPE")
    assert info.value.query_id == "q-9"


def test_connect_passes_settings_and_session_parameters(monkeypatch):
    seen = {}
    monkeypatch.setattr(snowflake.connector, "connect", lambda **kw: seen.update(kw) or "conn")
    ex = connect("bench", "WH", session_parameters={"USE_CACHED_RESULT": False},
                 settings=Settings(account="ORG-ACCT", auth="externalbrowser"))
    assert isinstance(ex, SnowflakeExecutor) and ex.conn == "conn" and ex.name == "bench"
    assert seen["warehouse"] == "WH" and seen["session_parameters"] == {"USE_CACHED_RESULT": False}


# ---- open_context ----------------------------------------------------------------------

SETTINGS = Settings(account="ORG-ACCT", auth="externalbrowser")


@pytest.fixture
def opened(monkeypatch):
    """Replaces connect() with one that hands out the fake's sessions and records the calls."""
    fake, calls = FakeSnowflake(), []

    def fake_connect(name, warehouse=None, *, session_parameters=None, settings=None):
        calls.append((name, warehouse, session_parameters))
        return getattr(fake, name)

    monkeypatch.setattr(snowbench.context, "connect", fake_connect)
    return fake, calls


def test_open_context_wires_both_sessions(opened, tmp_path):
    fake, calls = opened
    ctx = open_context(TemplateExperiment(), results_dir=tmp_path, settings=SETTINGS)

    assert isinstance(ctx, RunContext) and ctx.experiment_id == "template"
    assert calls == [("control", "SNOWBENCH_CTRL_WH", None),
                     ("bench", None, {"USE_CACHED_RESULT": False})]
    assert ctx.bench is fake.bench and ctx.control is fake.control
    assert ctx.warehouses.control is fake.control and ctx.metrics.control is fake.control
    assert [type(s) for s in ctx.stores] == [JsonlStore, SnowflakeStore]
    assert re.fullmatch(r"template-\d{8}T\d{6}Z-[0-9a-f]{6}", ctx.batch_id)
    assert ctx.scratch == f"{SETTINGS.database}.SCRATCH"


def test_open_context_options(opened, tmp_path):
    _, calls = opened

    class CacheExperiment(TemplateExperiment):
        result_cache = True

    ctx = open_context(CacheExperiment(), "my-batch", to_snowflake=False,
                       results_dir=tmp_path, settings=SETTINGS)
    assert calls[1][2] == {"USE_CACHED_RESULT": True}
    assert ctx.batch_id == "my-batch" and [type(s) for s in ctx.stores] == [JsonlStore]


def test_open_context_closes_control_if_bench_fails(monkeypatch):
    fake = FakeSnowflake()

    def fake_connect(name, warehouse=None, **kw):
        if name == "bench":
            raise RuntimeError("login failed")
        return fake.control

    monkeypatch.setattr(snowbench.context, "connect", fake_connect)
    with pytest.raises(RuntimeError, match="login failed"):
        open_context(TemplateExperiment(), settings=SETTINGS)
    assert fake.control.closed
