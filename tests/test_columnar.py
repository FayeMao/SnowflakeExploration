"""Offline checks; these never connect to Snowflake."""
from unittest.mock import Mock

import pytest

from snowbench.experiments.columnar import COLUMNS, ColumnarExperiment


def test_trials_keep_table_and_size_fixed_and_expand_columns():
    experiment = ColumnarExperiment()
    trials = experiment.trials()
    assert [trial.label for trial in trials] == [
        "01_cols", "02_cols", "04_cols", "08_cols", "16_cols"
    ]
    for trial, count in zip(trials, (1, 2, 4, 8, 16)):
        assert trial.config == {
            "table": "SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM",
            "columns": list(COLUMNS[:count]),
            "column_count": count,
            "warehouse_size": "XS",
        }
    assert experiment.cold_each_run is True
    assert experiment.result_cache is False


@pytest.mark.parametrize("count", (1, 2, 4, 8, 16))
def test_measurement_references_only_the_selected_columns(count):
    experiment = ColumnarExperiment()
    trial = next(t for t in experiment.trials() if t.config["column_count"] == count)
    ctx = Mock()
    experiment.run(ctx, trial, 1)
    ctx.measure.assert_called_once_with(
        f"SELECT HASH_AGG({', '.join(COLUMNS[:count])}) "
        "FROM SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM",
        step="main",
        extra={"column_count": count},
    )


@pytest.mark.parametrize("params", [
    {"scale": "TPCH_SF1; DROP TABLE x"},
    {"warehouse_size": "invalid"},
])
def test_invalid_settings_do_not_touch_snowflake(params):
    ctx = Mock()
    experiment = ColumnarExperiment(**params)
    with pytest.raises(ValueError):
        experiment.setup(ctx)
    assert ctx.mock_calls == []


def test_setup_and_cleanup_use_the_experiment_warehouse():
    experiment = ColumnarExperiment(scale="TPCH_SF10", warehouse_size="S")
    ctx = Mock()
    experiment.setup(ctx)
    ctx.warehouses.ensure.assert_called_once_with("SNOWBENCH_WH_COLUMNAR", "S")
    ctx.use_warehouse.assert_called_once_with("SNOWBENCH_WH_COLUMNAR")
    assert experiment.trials()[0].config["table"] == (
        "SNOWFLAKE_SAMPLE_DATA.TPCH_SF10.LINEITEM"
    )
    experiment.teardown(ctx)
    ctx.warehouses.suspend.assert_called_once_with("SNOWBENCH_WH_COLUMNAR")
