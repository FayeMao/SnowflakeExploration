"""Offline checks for the live resize experiment; never connect to Snowflake."""
from datetime import datetime, timezone
from unittest.mock import Mock, call

import pytest

from snowbench.experiments.resize_live import ResizeLiveExperiment

WH = "SNOWBENCH_WH_RESIZE_LIVE"
EARLIER = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 2, 15, 1, tzinfo=timezone.utc)


def scan(scale, table):
    return f"SELECT HASH_AGG(*) FROM SNOWFLAKE_SAMPLE_DATA.{scale}.{table}"


def alter(snowflake_size):
    return (f"ALTER WAREHOUSE {WH} SET WAREHOUSE_SIZE = {snowflake_size} "
            "WAIT_FOR_COMPLETION = TRUE")


def run(experiment, trial, monkeypatch, *, in_flight_status="SUCCESS", in_flight_ended=None,
        resize_status="SUCCESS", resize_ended=None):
    """Run one trial against a mock ctx. Sleep is recorded, not waited out."""
    slept = []
    monkeypatch.setattr("snowbench.experiments.resize_live.time.sleep", slept.append)
    ctx = Mock()
    ctx.warehouses.state.return_value = "STARTED"
    pending = Mock()
    pending.result.return_value = Mock(status=in_flight_status, ended_at=in_flight_ended)

    def measure(sql, step="main", extra=None):
        # The resize has to be issued while the scan's result() is still outstanding.
        if step == "resize":
            assert pending.wait_until_running.called
            assert pending.result.called is False
            assert slept == [experiment.params["resize_delay_s"]]
        return Mock(status=resize_status, ended_at=resize_ended)

    ctx.measure_async.return_value = pending
    ctx.measure.side_effect = measure
    experiment.run(ctx, trial, 1)
    return ctx, pending, slept


def test_trials_pair_each_resize_with_a_steady_baseline():
    experiment = ResizeLiveExperiment()
    trials = experiment.trials()
    assert [t.label for t in trials] == [
        "up_xs_to_m", "down_m_to_xs", "steady_xs", "steady_m",
    ]
    common = {"scale": "TPCH_SF10"}
    assert [t.config for t in trials] == [
        {**common, "from_size": "XS", "to_size": "M"},
        {**common, "from_size": "M", "to_size": "XS"},
        {**common, "from_size": "XS", "to_size": None},
        {**common, "from_size": "M", "to_size": None},
    ]
    assert [t.steps for t in trials] == [
        ("in_flight", "resize", "after_resize"),
        ("in_flight", "resize", "after_resize"),
        ("in_flight", "after_resize"),
        ("in_flight", "after_resize"),
    ]
    assert [t.description for t in trials] == [
        "Resize XS -> M while a scan is running",
        "Resize M -> XS while a scan is running",
        "Same queries at XS, no resize (baseline)",
        "Same queries at M, no resize (baseline)",
    ]
    # run() starts cold at each trial's own size. The runner's make_cold() would resume
    # the warehouse at whatever size the previous trial left.
    assert experiment.cold_each_run is False
    assert experiment.result_cache is False
    assert experiment.params["resize_delay_s"] == 2


@pytest.mark.parametrize("label, from_size, to_size, snowflake_size", [
    ("up_s_to_l", "S", "L", "LARGE"),
    ("down_l_to_s", "L", "S", "SMALL"),
])
def test_resize_is_issued_while_the_scan_is_still_running(
        label, from_size, to_size, snowflake_size, monkeypatch):
    experiment = ResizeLiveExperiment(scale="TPCH_SF100", small_size="S", large_size="L",
                                      resize_delay_s=5)
    trial = next(t for t in experiment.trials() if t.label == label)
    ctx, pending, slept = run(experiment, trial, monkeypatch,
                              in_flight_ended=LATER, resize_ended=EARLIER)
    base = {"from_size": from_size, "to_size": to_size}

    assert ctx.warehouses.method_calls == [
        call.suspend(WH), call.ensure(WH, from_size), call.resume(WH), call.state(WH),
    ]
    ctx.measure_async.assert_called_once_with(
        scan("TPCH_SF100", "LINEITEM"), step="in_flight", extra=base)
    pending.wait_until_running.assert_called_once_with()
    pending.result.assert_called_once_with()
    assert slept == [5]
    assert ctx.measure.call_args_list == [
        call(alter(snowflake_size), step="resize", extra=base),
        call(scan("TPCH_SF100", "ORDERS"), step="after_resize", extra={
            **base,
            "in_flight_status": "SUCCESS",
            "resize_status": "SUCCESS",
            "resize_done_mid_query": True,
        }),
    ]


@pytest.mark.parametrize("label, size", [("steady_s", "S"), ("steady_l", "L")])
def test_steady_runs_skip_the_resize(label, size, monkeypatch):
    experiment = ResizeLiveExperiment(scale="TPCH_SF1", small_size="S", large_size="L")
    trial = next(t for t in experiment.trials() if t.label == label)
    ctx, pending, slept = run(experiment, trial, monkeypatch, in_flight_status="FAILED_WITH_ERROR")

    assert ctx.warehouses.ensure.call_args == call(WH, size)
    ctx.measure_async.assert_called_once_with(
        scan("TPCH_SF1", "LINEITEM"), step="in_flight",
        extra={"from_size": size, "to_size": None})
    pending.result.assert_called_once_with()
    assert slept == [experiment.params["resize_delay_s"]]
    ctx.measure.assert_called_once_with(
        scan("TPCH_SF1", "ORDERS"), step="after_resize",
        extra={
            "from_size": size,
            "to_size": None,
            "in_flight_status": "FAILED_WITH_ERROR",
            "resize_status": None,
            "resize_done_mid_query": None,
        })
    assert all("ALTER WAREHOUSE" not in c.args[0] for c in ctx.measure.call_args_list)


@pytest.mark.parametrize("resize_ended, scan_ended, done", [
    (EARLIER, LATER, True),
    (LATER, EARLIER, False),
    (EARLIER, EARLIER, True),
    (None, LATER, None),
    (EARLIER, None, None),
], ids=["during", "after", "same_instant", "scan_open", "resize_open"])
def test_after_resize_records_whether_the_resize_landed_mid_scan(
        resize_ended, scan_ended, done, monkeypatch):
    experiment = ResizeLiveExperiment()
    trial = experiment.trials()[0]
    ctx, _, _ = run(experiment, trial, monkeypatch,
                    in_flight_ended=scan_ended, resize_ended=resize_ended,
                    in_flight_status="FAILED_WITH_ERROR")
    assert ctx.measure.call_args_list[-1].kwargs["extra"]["resize_done_mid_query"] is done
    assert ctx.measure.call_args_list[-1].kwargs["extra"]["in_flight_status"] == "FAILED_WITH_ERROR"


def test_cold_start_times_out_if_the_warehouse_never_starts(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr("snowbench.experiments.resize_live.time.monotonic", lambda: clock["t"])
    monkeypatch.setattr("snowbench.experiments.resize_live.time.sleep",
                        lambda seconds: clock.__setitem__("t", clock["t"] + seconds))
    ctx = Mock()
    ctx.warehouses.state.return_value = "SUSPENDED"

    with pytest.raises(TimeoutError, match="not STARTED"):
        ResizeLiveExperiment()._start_cold(ctx, WH, "XS")

    assert ctx.warehouses.method_calls[:3] == [
        call.suspend(WH), call.ensure(WH, "XS"), call.resume(WH),
    ]
    assert ctx.warehouses.state.called


@pytest.mark.parametrize("params", [
    {"scale": "TPCH_SF1; DROP TABLE x"},
    {"scale": "TPCH_SF5"},
    {"small_size": "HUGE"},
    {"large_size": "huge"},
    {"small_size": "M", "large_size": "XS"},
    {"small_size": "S", "large_size": "S"},
])
def test_invalid_settings_do_not_touch_snowflake(params):
    # The runner calls trials() before setup(), so a rejection here never reaches Snowflake.
    ctx = Mock()
    experiment = ResizeLiveExperiment(**params)
    with pytest.raises(ValueError):
        experiment.trials()
        experiment.setup(ctx)
    assert ctx.mock_calls == []


def test_setup_and_teardown_leave_the_warehouse_at_the_small_size():
    experiment = ResizeLiveExperiment(small_size="S", large_size="XL")
    ctx = Mock()

    experiment.setup(ctx)
    assert ctx.method_calls == [
        call.warehouses.ensure(WH, "S"),
        call.use_warehouse(WH),
    ]

    ctx.reset_mock()
    experiment.teardown(ctx)
    assert ctx.method_calls == [
        call.warehouses.suspend(WH),
        call.warehouses.ensure(WH, "S"),
    ]
