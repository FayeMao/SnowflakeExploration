"""Run a SQL file as the runner user in .env (e.g. the results schema).

    python scripts/run_sql.py sql/01_results_schema.sql

Statements run in order and it stops at the first error. Not for 00_account_setup.sql: that
one needs ACCOUNTADMIN, so it's run in Snowsight.
"""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))  # import snowbench without installing it

from snowbench.config import ConfigError, Settings  # noqa: E402


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    import snowflake.connector

    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        sys.exit(f"config: {exc}")
    with open(sys.argv[1], encoding="utf-8") as f:
        sql = f.read()
    conn = snowflake.connector.connect(**settings.connect_kwargs(settings.control_warehouse))
    try:
        for cur in conn.execute_stream(io.StringIO(sql)):
            code = [ln for ln in cur.query.splitlines() if ln.strip() and not ln.lstrip().startswith("--")]
            print("ok ", " ".join(code[0].split())[:100] if code else "")
    except snowflake.connector.errors.ProgrammingError as exc:
        sys.exit(f"failed: {exc}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
