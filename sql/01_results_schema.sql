-- =====================================================================================
-- snowbench results schema. THIS IS THE CONTRACT WITH THE DASHBOARD SIDE.
-- Column names are what the Grafana panels query. Any change (new table, view, column,
-- rename) needs agreement from both the runner owner (Ryan) and the dashboard owners.
-- Run as SNOWBENCH_ROLE after 00_account_setup.sql. Idempotent: safe to re-run. Easiest is
-- as the runner, from the repo root:   python scripts/run_sql.py sql/01_results_schema.sql
-- (In Snowsight, select all before Run: Run alone only executes the statement under the
-- cursor, and your login needs SNOWBENCH_ROLE.)
-- =====================================================================================
USE ROLE SNOWBENCH_ROLE;
USE WAREHOUSE SNOWBENCH_CTRL_WH;
CREATE SCHEMA IF NOT EXISTS SNOWBENCH.RESULTS;
USE SCHEMA SNOWBENCH.RESULTS;

-- One row per Snowflake claim under test.
CREATE TABLE IF NOT EXISTS EXPERIMENTS (
  EXPERIMENT_ID  STRING PRIMARY KEY,         -- e.g. 'columnar'
  NAME           STRING,
  CLAIM          STRING,
  HYPOTHESIS     STRING,
  UPDATED_AT     TIMESTAMP_LTZ DEFAULT CURRENT_TIMESTAMP()
);

-- One row per configuration being compared within an experiment.
CREATE TABLE IF NOT EXISTS TRIALS (
  TRIAL_ID       STRING PRIMARY KEY,         -- '<experiment_id>:<label>', e.g. 'columnar:04_cols'
  EXPERIMENT_ID  STRING,
  LABEL          STRING,                     -- short x-axis label
  SORT_ORDER     INT,                        -- order to show trials in
  DESCRIPTION    STRING,
  CONFIG         VARIANT,                    -- whatever differs between trials, e.g. {"warehouse_size":"M"}
  UPDATED_AT     TIMESTAMP_LTZ DEFAULT CURRENT_TIMESTAMP()
);

-- One row per invocation of the runner. Rerunning an experiment makes a new batch, so
-- old and new results never mix. IS_OFFICIAL marks the batch the report uses.
CREATE TABLE IF NOT EXISTS BATCHES (
  BATCH_ID       STRING PRIMARY KEY,
  EXPERIMENT_ID  STRING,
  STARTED_AT     TIMESTAMP_LTZ,
  FINISHED_AT    TIMESTAMP_LTZ,
  STATUS         STRING,                     -- RUNNING | SUCCESS | FAILED | CANCELLED
  RUNS_PER_TRIAL INT,
  IS_OFFICIAL    BOOLEAN,
  PARAMS         VARIANT,
  GIT_SHA        STRING,
  NOTES          STRING,
  RUNNER_VERSION STRING
);

-- One row per measurement (normally one measured query in one repetition of a trial).
CREATE TABLE IF NOT EXISTS RUNS (
  RUN_ID                 STRING PRIMARY KEY,
  BATCH_ID               STRING,
  EXPERIMENT_ID          STRING,
  TRIAL_ID               STRING,
  RUN_NUMBER             INT,                -- 1..RUNS_PER_TRIAL
  STEP                   STRING,             -- 'main', or a name when one run has several measurements
  QUERY_ID               STRING,             -- open in Snowsight for the query profile
  STATUS                 STRING,             -- SUCCESS | FAILED_WITH_ERROR | CLIENT_ERROR ...
  ERROR_MESSAGE          STRING,
  WAREHOUSE_NAME         STRING,
  WAREHOUSE_SIZE         STRING,
  WAREHOUSE_TYPE         STRING,
  STARTED_AT             TIMESTAMP_LTZ,
  ENDED_AT               TIMESTAMP_LTZ,
  TOTAL_ELAPSED_MS       NUMBER(38,3),
  COMPILATION_MS         NUMBER(38,3),
  EXECUTION_MS           NUMBER(38,3),       -- main runtime metric (excludes queueing/compile)
  QUEUED_PROVISIONING_MS NUMBER(38,3),
  QUEUED_OVERLOAD_MS     NUMBER(38,3),
  BYTES_SCANNED          NUMBER(38,0),
  ROWS_PRODUCED          NUMBER(38,0),
  PARTITIONS_SCANNED     NUMBER(38,0),
  PARTITIONS_TOTAL       NUMBER(38,0),
  PCT_SCANNED_FROM_CACHE FLOAT,              -- 0-100, weighted by bytes across table scans
  BYTES_SPILLED_LOCAL    NUMBER(38,0),
  BYTES_SPILLED_REMOTE   NUMBER(38,0),
  ESTIMATED_CREDITS      FLOAT,              -- size credits/hr x execution time (not billed amount)
  CLIENT_WALL_MS         NUMBER(38,3),       -- seen from Python, includes network
  EXTRA                  VARIANT,            -- experiment-specific measurements
  RECORDED_AT            TIMESTAMP_LTZ DEFAULT CURRENT_TIMESTAMP()
);

-- ---- Views for Grafana ------------------------------------------------------------
-- Every run with its labels attached. Good for scatter/box plots.
CREATE OR REPLACE VIEW V_RUNS AS
SELECT r.*,
       e.NAME  AS EXPERIMENT_NAME,
       t.LABEL AS TRIAL_LABEL,
       t.SORT_ORDER AS TRIAL_SORT,
       t.CONFIG AS TRIAL_CONFIG,
       b.IS_OFFICIAL,
       b.STARTED_AT AS BATCH_STARTED_AT
FROM RUNS r
JOIN TRIALS t      ON t.TRIAL_ID = r.TRIAL_ID
JOIN EXPERIMENTS e ON e.EXPERIMENT_ID = r.EXPERIMENT_ID
JOIN BATCHES b     ON b.BATCH_ID = r.BATCH_ID;

-- One row per (batch, trial, step): the numbers you chart.
CREATE OR REPLACE VIEW V_TRIAL_SUMMARY AS
SELECT BATCH_ID, EXPERIMENT_ID, EXPERIMENT_NAME, TRIAL_ID, TRIAL_LABEL, TRIAL_SORT, STEP,
       IS_OFFICIAL, BATCH_STARTED_AT,
       COUNT(*)                         AS N_RUNS,
       COUNT_IF(STATUS <> 'SUCCESS')    AS N_FAILED,
       MEDIAN(EXECUTION_MS)             AS MEDIAN_EXECUTION_MS,
       AVG(EXECUTION_MS)                AS AVG_EXECUTION_MS,
       STDDEV(EXECUTION_MS)             AS STDDEV_EXECUTION_MS,
       MIN(EXECUTION_MS)                AS MIN_EXECUTION_MS,
       MAX(EXECUTION_MS)                AS MAX_EXECUTION_MS,
       MEDIAN(TOTAL_ELAPSED_MS)         AS MEDIAN_ELAPSED_MS,
       AVG(BYTES_SCANNED)               AS AVG_BYTES_SCANNED,
       AVG(PARTITIONS_SCANNED)          AS AVG_PARTITIONS_SCANNED,
       AVG(PARTITIONS_TOTAL)            AS AVG_PARTITIONS_TOTAL,
       AVG(PCT_SCANNED_FROM_CACHE)      AS AVG_PCT_FROM_CACHE,
       AVG(ESTIMATED_CREDITS)           AS AVG_ESTIMATED_CREDITS,
       SUM(ESTIMATED_CREDITS)           AS TOTAL_ESTIMATED_CREDITS
FROM V_RUNS
GROUP BY ALL;

-- The batch to show per experiment: newest official batch, else newest successful one.
CREATE OR REPLACE VIEW V_CURRENT_BATCH AS
SELECT EXPERIMENT_ID, BATCH_ID
FROM BATCHES
WHERE STATUS = 'SUCCESS'
QUALIFY ROW_NUMBER() OVER (PARTITION BY EXPERIMENT_ID
                           ORDER BY IS_OFFICIAL DESC NULLS LAST, STARTED_AT DESC NULLS LAST) = 1;

CREATE OR REPLACE VIEW V_CURRENT_SUMMARY AS
SELECT s.* FROM V_TRIAL_SUMMARY s JOIN V_CURRENT_BATCH c USING (EXPERIMENT_ID, BATCH_ID);

-- ---- Read access for Grafana -------------------------------------------------------
-- The future grants in 00_account_setup.sql already cover new objects (they need
-- ACCOUNTADMIN); these cover objects that existed before them.
GRANT USAGE ON DATABASE SNOWBENCH TO ROLE SNOWBENCH_READER;
GRANT USAGE ON SCHEMA SNOWBENCH.RESULTS TO ROLE SNOWBENCH_READER;
GRANT SELECT ON ALL TABLES IN SCHEMA SNOWBENCH.RESULTS TO ROLE SNOWBENCH_READER;
GRANT SELECT ON ALL VIEWS  IN SCHEMA SNOWBENCH.RESULTS TO ROLE SNOWBENCH_READER;
