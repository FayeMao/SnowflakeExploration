
"""Offline checks for the caching experiment; never connect to Snowflake."""
from unittest.mock import Mock, call

import pytest

from snowbench.experiments.caching import CachingExperiment


def test_trial_uses_expected_table_and_warehouse_settings():
    experiment = CachingExperiment()
    trials = experiment.trials()

    assert len(trials) == 1

    trial = trials[0]

    assert trial.label == "cold_warm"
    assert trial.config == {
        "table": "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM",
        "warehouse_size": "XS",
    }
    assert trial.steps == ("cold", "warm")

    assert experiment.default_runs == 3
    assert experiment.cold_each_run is True
    assert experiment.result_cache is False


def test_measurements_use_same_query_for_cold_and_warm_cache():
    experiment = CachingExperiment()
    trial = experiment.trials()[0]
    ctx = Mock()

    experiment.run(ctx, trial, 1)

    expected_query = (
        "SELECT HASH_AGG(L_ORDERKEY, L_PARTKEY, L_EXTENDEDPRICE) "
        "FROM SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM"
    )

    assert ctx.measure.call_args_list == [
        call(expected_query, step="cold"),
        call(expected_query, step="warm"),
    ]


@pytest.mark.parametrize("params", [
    {"scale": "TPCH_SF1; DROP TABLE x"},
    {"warehouse_size": "invalid"},
])
def test_invalid_settings_do_not_touch_snowflake(params):
    ctx = Mock()
    experiment = CachingExperiment(**params)

    with pytest.raises(ValueError):
        experiment.setup(ctx)

    assert ctx.mock_calls == []


def test_setup_and_cleanup_use_the_experiment_warehouse():
    experiment = CachingExperiment(
        scale="TPCH_SF10",
        warehouse_size="S",
    )
    ctx = Mock()

    experiment.setup(ctx)

    ctx.warehouses.ensure.assert_called_once_with(
        "SNOWBENCH_WH_CACHING", "S"
    )
    ctx.use_warehouse.assert_called_once_with("SNOWBENCH_WH_CACHING")

    assert experiment.trials()[0].config["table"] == (
        "SNOWFLAKE_SAMPLE_DATA.TPCH_SF10.LINEITEM"
    )

    experiment.teardown(ctx)

    ctx.warehouses.suspend.assert_called_once_with(
        "SNOWBENCH_WH_CACHING"
    )
