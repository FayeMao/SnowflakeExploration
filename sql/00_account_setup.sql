-- =====================================================================================
-- snowbench one-time account setup. Run in a Snowsight worksheet as ACCOUNTADMIN.
-- Before running: generate key pairs (README "Setup", step 2) and paste each PUBLIC key
-- body (no BEGIN/END lines, no newlines) into the RSA_PUBLIC_KEY values below.
-- Safe to re-run: everything is IF NOT EXISTS or an idempotent GRANT.
-- =====================================================================================
USE ROLE ACCOUNTADMIN;

-- ---- Credit guardrail: protects the $400 trial budget ------------------------------
-- 1 credit costs roughly $2-4 depending on edition/region; check Admin > Cost Management.
-- Set CREDIT_QUOTA to what you can afford to burn; warehouses suspend at 100%.
CREATE RESOURCE MONITOR IF NOT EXISTS SNOWBENCH_MONITOR
  WITH CREDIT_QUOTA = 100
  FREQUENCY = NEVER
  START_TIMESTAMP = IMMEDIATELY
  TRIGGERS ON 50 PERCENT DO NOTIFY
           ON 80 PERCENT DO NOTIFY
           ON 100 PERCENT DO SUSPEND;
ALTER ACCOUNT SET RESOURCE_MONITOR = SNOWBENCH_MONITOR;

-- ---- Sample data -------------------------------------------------------------------
-- Most accounts already have SNOWFLAKE_SAMPLE_DATA. If yours doesn't, uncomment:
-- CREATE DATABASE SNOWFLAKE_SAMPLE_DATA FROM SHARE SFC_SAMPLES.SAMPLE_DATA;

-- ---- Runner role -------------------------------------------------------------------
CREATE ROLE IF NOT EXISTS SNOWBENCH_ROLE;
GRANT ROLE SNOWBENCH_ROLE TO ROLE SYSADMIN;
GRANT CREATE WAREHOUSE ON ACCOUNT TO ROLE SNOWBENCH_ROLE;      -- runner creates bench warehouses
GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE_SAMPLE_DATA TO ROLE SNOWBENCH_ROLE;

CREATE WAREHOUSE IF NOT EXISTS SNOWBENCH_CTRL_WH
  WITH WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE
  COMMENT = 'snowbench bookkeeping: metric lookups and result writes. Never benchmarked.';
GRANT USAGE, OPERATE, MONITOR ON WAREHOUSE SNOWBENCH_CTRL_WH TO ROLE SNOWBENCH_ROLE;

CREATE DATABASE IF NOT EXISTS SNOWBENCH;
GRANT OWNERSHIP ON DATABASE SNOWBENCH TO ROLE SNOWBENCH_ROLE COPY CURRENT GRANTS;

-- ---- Runner user (key-pair auth; Snowflake no longer allows password-only logins) --
CREATE USER IF NOT EXISTS SNOWBENCH_RUNNER
  TYPE = SERVICE
  DEFAULT_ROLE = SNOWBENCH_ROLE
  DEFAULT_WAREHOUSE = SNOWBENCH_CTRL_WH
  RSA_PUBLIC_KEY = '<PASTE_RUNNER_PUBLIC_KEY>';
GRANT ROLE SNOWBENCH_ROLE TO USER SNOWBENCH_RUNNER;

-- Optional: let your own Snowsight login use the runner role (to browse results):
-- GRANT ROLE SNOWBENCH_ROLE TO USER <your_login_name>;

-- ---- Read-only role + user for Grafana ---------------------------------------------
CREATE ROLE IF NOT EXISTS SNOWBENCH_READER;
GRANT ROLE SNOWBENCH_READER TO ROLE SYSADMIN;
GRANT USAGE ON WAREHOUSE SNOWBENCH_CTRL_WH TO ROLE SNOWBENCH_READER;

CREATE USER IF NOT EXISTS SNOWBENCH_GRAFANA
  TYPE = SERVICE
  DEFAULT_ROLE = SNOWBENCH_READER
  DEFAULT_WAREHOUSE = SNOWBENCH_CTRL_WH
  RSA_PUBLIC_KEY = '<PASTE_GRAFANA_PUBLIC_KEY>';
GRANT ROLE SNOWBENCH_READER TO USER SNOWBENCH_GRAFANA;

-- Next: run sql/01_results_schema.sql (it also grants SNOWBENCH_READER read access).
