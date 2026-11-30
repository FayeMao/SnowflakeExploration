"""Offline checks; these never connect to Snowflake."""
from unittest.mock import Mock

import pytest

from snowbench.experiments.pruning import DATE_FILTER, LAYOUTS, PruningExperiment

SCRATCH = "BENCH_DB.SCRATCH"


def make_ctx():
    ctx = Mock()
    ctx.scratch_schema = SCRATCH
    return ctx


def table(layout, scale="TPCH_SF10"):
    return f"{SCRATCH}.PRUNING_LINEITEM_{scale}_{layout.upper()}"


def test_trials_vary_only_layout_and_filter():
    experiment = PruningExperiment()
    trials = experiment.trials()
    assert [t.label for t in trials] == [
        "sorted_filter", "shuffled_filter", "sorted_full_scan", "sorted_other_column"
    ]
    common = {"scale": "TPCH_SF10", "warehouse_size": "XS"}
    assert [t.config for t in trials] == [
        {**common, "layout": "sorted", "where": DATE_FILTER},
        {**common, "layout": "shuffled", "where": DATE_FILTER},
        {**common, "layout": "sorted", "where": "TRUE"},
        {**common, "layout": "sorted", "where": "L_ORDERKEY <= 750000"},
    ]
    assert experiment.cold_each_run is True
    # A cached result would report 0 partitions scanned and hide pruning entirely.
    assert experiment.result_cache is False


@pytest.mark.parametrize("scale, max_key", [
    ("TPCH_SF1", 75_000),
    ("TPCH_SF10", 750_000),
    ("TPCH_SF100", 7_500_000),
    ("TPCH_SF1000", 75_000_000),
])
def test_orderkey_filter_scales_to_about_one_eightieth(scale, max_key):
    trials = PruningExperiment(scale=scale).trials()
    other = next(t for t in trials if t.label == "sorted_other_column")
    assert other.config["where"] == f"L_ORDERKEY <= {max_key}"


def test_layouts_sort_by_ship_date_and_by_a_hash():
    assert LAYOUTS == {
        "sorted": "L_SHIPDATE",
        "shuffled": "HASH(L_ORDERKEY, L_LINENUMBER)",
    }


@pytest.mark.parametrize("label", [
    "sorted_filter", "shuffled_filter", "sorted_full_scan", "sorted_other_column",
])
def test_measurement_uses_the_trial_layout_and_filter(label):
    experiment = PruningExperiment()
    trial = next(t for t in experiment.trials() if t.label == label)
    ctx = make_ctx()
    experiment.run(ctx, trial, 1)
    layout, where = trial.config["layout"], trial.config["where"]
    ctx.measure.assert_called_once_with(
        f"SELECT HASH_AGG(*) FROM {table(layout)} WHERE {where}",
        step="main",
        extra={"layout": layout, "where": where},
    )


def test_sorted_and_shuffled_tables_are_distinct_and_named_by_scale():
    experiment = PruningExperiment(scale="TPCH_SF100")
    ctx = make_ctx()
    assert experiment._table(ctx, "sorted") == table("sorted", "TPCH_SF100")
    assert experiment._table(ctx, "shuffled") == table("shuffled", "TPCH_SF100")


def test_trials_reject_unknown_scale():
    with pytest.raises(ValueError):
        PruningExperiment(scale="TPCH_SF1; DROP TABLE x").trials()


@pytest.mark.parametrize("params", [
    {"scale": "TPCH_SF1; DROP TABLE x"},
    {"warehouse_size": "invalid"},
])
def test_invalid_settings_do_not_touch_snowflake(params):
    ctx = make_ctx()
    experiment = PruningExperiment(**params)
    with pytest.raises(ValueError):
        experiment.setup(ctx)
    assert ctx.mock_calls == []


def test_setup_builds_both_copies_on_the_experiment_warehouse():
    experiment = PruningExperiment(scale="TPCH_SF100", warehouse_size="S")
    ctx = make_ctx()
    experiment.setup(ctx)
    ctx.warehouses.ensure.assert_called_once_with("SNOWBENCH_WH_PRUNING", "S")
    ctx.use_warehouse.assert_called_once_with("SNOWBENCH_WH_PRUNING")
    source = "SNOWFLAKE_SAMPLE_DATA.TPCH_SF100.LINEITEM"
    assert [c.args[0] for c in ctx.execute.call_args_list] == [
        f"CREATE OR REPLACE TABLE {table('sorted', 'TPCH_SF100')} AS "
        f"SELECT * FROM {source} ORDER BY L_SHIPDATE",
        f"CREATE OR REPLACE TABLE {table('shuffled', 'TPCH_SF100')} AS "
        f"SELECT * FROM {source} ORDER BY HASH(L_ORDERKEY, L_LINENUMBER)",
    ]
    # No CLUSTER BY, so automatic clustering never reorders the tables.
    assert all("CLUSTER BY" not in c.args[0] for c in ctx.execute.call_args_list)


def test_teardown_drops_both_tables_and_suspends():
    experiment = PruningExperiment()
    ctx = make_ctx()
    experiment.teardown(ctx)
    assert [c.args[0] for c in ctx.execute.call_args_list] == [
        f"DROP TABLE IF EXISTS {table('sorted')}",
        f"DROP TABLE IF EXISTS {table('shuffled')}",
    ]
    ctx.warehouses.suspend.assert_called_once_with("SNOWBENCH_WH_PRUNING")


def test_teardown_suspends_even_if_a_drop_fails():
    experiment = PruningExperiment()
    ctx = make_ctx()
    ctx.execute.side_effect = RuntimeError("drop failed")
    with pytest.raises(RuntimeError):
        experiment.teardown(ctx)
    ctx.warehouses.suspend.assert_called_once_with("SNOWBENCH_WH_PRUNING")