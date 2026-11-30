"""Tests marked `snowflake` use the real account in .env and spend credits. They only run with
`pytest --snowflake`; CI has no credentials and never passes it."""
from __future__ import annotations

import pytest


def pytest_addoption(parser):
    parser.addoption("--snowflake", action="store_true",
                     help="also run the tests that use the real Snowflake account in .env")


def pytest_configure(config):
    config.addinivalue_line("markers", "snowflake: uses the real Snowflake account in .env")


@pytest.fixture(scope="session")
def settings():
    """.env, for the snowflake tests."""
    from snowbench.config import Settings
    return Settings.from_env()


def pytest_collection_modifyitems(config, items):
    if config.getoption("--snowflake"):
        return
    skip = pytest.mark.skip(reason="uses the real Snowflake account; run with --snowflake")
    for item in items:
        if "snowflake" in item.keywords:
            item.add_marker(skip)
