# Columnar storage experiment

Implementation: `snowbench/experiments/columnar.py`, class `ColumnarExperiment`.

Compare explicit nested subsets of 1, 2, 4, 8 and 16 columns from the same
`SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM` table. The default warehouse is XS,
with three repetitions per trial (5 × 3 = 15 measurements). No custom data
loading is required, but the account must have access to the sample database.
The scale and warehouse size can be changed through the experiment parameters.

For example, the two-column trial executes:

```sql
SELECT HASH_AGG(L_ORDERKEY, L_PARTKEY)
FROM SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM
```

Every query names its columns explicitly, including the 16-column trial; there
is no `SELECT *` or `HASH_AGG(*)`. The aggregate returns one value while using
the selected columns. This follows the TA's feedback on explicit subsets.

## Runner requirements

The experiment uses only the template's existing context calls: `measure`,
`use_warehouse`, `warehouses.ensure`, and `warehouses.suspend`.
The runner must honor `result_cache = False` and `cold_each_run = True` before
each measurement, including the first one. It must also invoke teardown on
failure. Teardown suspends the dedicated warehouse, following the template's
cleanup implementation. It does not drop the shared sample data or warehouse.

Record bytes scanned as the main metric, and execution time, partitions scanned
and cache fraction as supporting metrics. Trial configuration saves the exact
column list, count, table and warehouse size; measurement metadata also includes
the column count for charting. Check cache fractions to verify cold conditions.

## Interpretation

Plot bytes scanned against column count and show the repeated measurements.
An increasing trend is evidence consistent with column-level reading, not proof
of the internal storage implementation. Do not expect proportional increases:
the selected columns differ in data type, width and compression. Execution time
also includes hashing work, so timing alone cannot isolate storage behavior.
If results are flat or noisy, inspect scan metrics and cache controls before
drawing a conclusion. No live results have been collected yet.

## Offline validation

```bash
python -m pytest -q
```

Tests check trial subsets, explicit query arguments, cache-control flags,
parameter rejection before warehouse operations, and setup/cleanup calls.
They do not validate Snowflake permissions, query plans, measured performance
or the runner's implementation of cache controls.

References:
- [HASH_AGG](https://docs.snowflake.com/en/sql-reference/functions/hash_agg)
- [Query history metrics](https://docs.snowflake.com/en/sql-reference/account-usage/query_history)
- [Warehouse caching](https://docs.snowflake.com/en/user-guide/performance-query-warehouse-cache)
