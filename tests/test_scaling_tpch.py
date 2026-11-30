from unittest.mock import Mock

import pytest

from snowbench.experiments.scaling_tpch import ScalingTPCHExperiment


def test_identical_workload_across_distinct_warehouses():
    exp = ScalingTPCHExperiment()
    ctx = Mock()
    trials = exp.trials()
    assert [t.label for t in trials] == ["xs", "s", "m"]
    assert len({exp.warehouse_for(t) for t in trials}) == 3
    for trial in trials:
        exp.run(ctx, trial, 1)
    calls = ctx.measure.call_args_list
    assert len(calls) == 3
    assert len({call.args[0] for call in calls}) == 1
    assert "TPCH_SF1.LINEITEM" in calls[0].args[0]
    assert [c.kwargs["extra"]["credits_per_hour"] for c in calls] == [1, 2, 4]
    assert exp.cold_each_run and not exp.result_cache
    assert ctx.use_warehouse.call_count == 3
    assert ctx.warehouses.suspend.call_count == 3


@pytest.mark.parametrize("params", [
    {"scale": "bad; SQL"}, {"warehouse_sizes": "XS"},
    {"warehouse_sizes": ("XS", "M")}, {"warehouse_sizes": ("S", "XS")},
    {"warehouse_sizes": ("XS", "XS")}, {"warehouse_sizes": ("XS", "bad")},
    {"credits_per_hour": (1,)}, {"credits_per_hour": (1, -2, 4)},
    {"credits_per_hour": (1, float("nan"), 4)},
    {"credits_per_hour": (1, True, 4)},
])
def test_validation_precedes_warehouse_operations(params):
    ctx = Mock()
    with pytest.raises(ValueError):
        ScalingTPCHExperiment(**params).setup(ctx)
    assert not ctx.mock_calls


def test_failure_suspends_active_warehouse():
    exp = ScalingTPCHExperiment()
    trial = exp.trials()[0]
    ctx = Mock()
    ctx.measure.side_effect = RuntimeError("query failed")
    with pytest.raises(RuntimeError, match="query failed"):
        exp.run(ctx, trial, 1)
    ctx.warehouses.suspend.assert_called_once_with(exp.warehouse_for(trial))


def test_setup_and_teardown_visit_every_warehouse_even_after_cleanup_failure():
    exp = ScalingTPCHExperiment()
    ctx = Mock()
    exp.setup(ctx)
    assert ctx.warehouses.ensure.call_count == 3
    assert ctx.warehouses.suspend.call_count == 3
    ctx.reset_mock()
    ctx.warehouses.suspend.side_effect = [RuntimeError("failed"), None, None]
    with pytest.raises(RuntimeError, match="failed"):
        exp.teardown(ctx)
    assert ctx.warehouses.suspend.call_count == 3


def test_custom_configuration_and_missing_trial():
    exp = ScalingTPCHExperiment(scale="TPCH_SF10", warehouse_sizes=("S", "M"),
                                credits_per_hour=(2.5, 5))
    assert exp.trials()[0].config["scale"] == "TPCH_SF10"
    assert exp.trials()[0].config["credits_per_hour"] == 2.5
    with pytest.raises(ValueError, match="requires a trial"):
        exp.warehouse_for(None)
