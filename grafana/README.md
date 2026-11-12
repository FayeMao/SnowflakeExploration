# grafana

Owned by the dashboard teammates. Put Grafana dashboard JSON exports here.

Data source: Snowflake, user `SNOWBENCH_GRAFANA` (key-pair auth), role `SNOWBENCH_READER`,
warehouse `SNOWBENCH_CTRL_WH`. Start from the `V_CURRENT_SUMMARY` view; the full results
contract is in the root `README.md` and `sql/01_results_schema.sql`.
