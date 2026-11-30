# Warehouse scaling experiment

`ScalingTPCHExperiment` in `snowbench/experiments/scaling_tpch.py` compares the
same Q1-style pricing summary over TPC-H sample LINEITEM data on XS, S and M
warehouses. It is a single-query experiment, not the full TPC-H benchmark or
an official TPC-H result. Three repetitions per size give nine measurements.
Defaults use TPCH_SF1 for a cheap initial run; increase the scale deliberately
if queries are too short to expose scaling. Short queries may be dominated by
fixed overhead and need not speed up twofold.

Only warehouse size changes. Query text, cutoff date and dataset stay fixed.
The query returns a small grouped summary. Result reuse is disabled and each
measurement requests a cold warehouse cache. Trial labels are xs, s, m; step
is main. Configurable parameters are scale, warehouse_sizes (adjacent ascending
sizes), and credits_per_hour (one positive rate per size).

## Integration with Ryan's runner

The runner is not present yet. It must:

- Validate trials before setup and call teardown even on failure.
- Call warehouse_for(trial), never warehouse_for(None), for this experiment.
- Use dedicated single-cluster STANDARD warehouses of the same generation and
  configuration, with query acceleration disabled and no concurrent workloads.
- Honor cold_each_run and result_cache before every query; selecting a warehouse
  is not itself a cache reset. Ensure provisioning is complete before measuring.
- Support resuming suspended warehouses (auto-resume or explicit runner action).
- Collect execution time, total elapsed time, provisioning/queue time, bytes
  scanned, cache fraction and spilling. Keep provisioning separate from execution.

Setup ensures each warehouse and immediately suspends it. run selects its trial's
warehouse, measures once and suspends it in finally. Teardown attempts to suspend
all configured warehouses even if one cleanup fails. Warehouses are retained,
following the existing template; no sample tables are modified. Auto-suspend
should also be configured as a fallback for an interrupted process.

## Comparing time and credits

For adjacent sizes A and B, compare median execution times:

- Speedup = median_execution_ms_A / median_execution_ms_B. Hypothesis: about 2.
- Execution-time credit estimate = execution_ms / 3,600,000 × credits_per_hour.
- Estimate ratio = estimated_credits_B / estimated_credits_A. Hypothesis: about 1
  when the rate doubles and execution time halves.

Example: 20 seconds × 1 credit/hour / 3600 = 0.00556 credits;
10 seconds × 2 credits/hour / 3600 = 0.00556 credits.
These are illustrative estimates, not observations or actual billed amounts.

The default rates 1, 2, 4 are the documented Gen1 STANDARD model. Verify warehouse
generation and account rates before live use; pass explicit matching rates for
other configurations. The experiment saves those assumptions as metadata and
does not compute billing from client wall-clock time. The runner/dashboard must
calculate estimates using measured execution time.

Actual billed credits differ: there is a 60-second minimum each time a warehouse
resumes, plus provisioning/idle time and potentially other charges. Cold resets
and suspension between repetitions can make this difference substantial. For
actual batch cost, use warehouse metering for dedicated warehouses over the
complete batch interval; report it separately from query execution estimates.
Do not conclude equal actual credits from equal execution-time estimates.

Do not assume a positive result: report repeated timings and variation, scan
metrics and any spilling. A single query and dataset cannot establish universal
linear scaling. No live Snowflake measurements have been collected.

## Validation

Run `python -m pytest -q`. Offline mocks check identical query text across sizes,
trial routing, parameter validation and cleanup after query/cleanup failures.
They do not verify Snowflake SQL execution, warehouse settings, cache resets,
performance or billing. The runner/CLI registration remains integration work.

References:
- https://docs.snowflake.com/en/user-guide/performance-query-warehouse-size
- https://docs.snowflake.com/en/user-guide/cost-understanding-compute
