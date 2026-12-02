-- =====================================================================================
-- snowbench one-time account setup. Run in a Snowsight worksheet as ACCOUNTADMIN.
--
-- Before running:
--   1. Set the worksheet's role to ACCOUNTADMIN (top right). The block below can't switch
--      roles itself.
--   2. Generate the runner's key pair (README "Setup", step 1) and paste its PUBLIC key body
--      (one line, no BEGIN/END lines) over <PASTE_RUNNER_PUBLIC_KEY> below.
--
-- Everything is one EXECUTE IMMEDIATE block, so Snowsight's Run (Ctrl+Enter) runs all of it
-- wherever the cursor is; Run on separate statements only runs the one under the cursor.
-- It returns 'snowbench setup done'. If a statement fails, the error gives its line.
-- Safe to re-run: everything is IF NOT EXISTS, an idempotent GRANT, or re-sets a value.
-- =====================================================================================
EXECUTE IMMEDIATE $$
BEGIN
  -- ---- Credit guardrail: protects the $400 trial budget ----------------------------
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

  -- ---- Sample data -----------------------------------------------------------------
  -- Most accounts already have SNOWFLAKE_SAMPLE_DATA. If the IMPORTED PRIVILEGES grant
  -- below fails because it's missing, uncomment:
  -- CREATE DATABASE SNOWFLAKE_SAMPLE_DATA FROM SHARE SFC_SAMPLES.SAMPLE_DATA;

  -- ---- Roles -----------------------------------------------------------------------
  CREATE ROLE IF NOT EXISTS SNOWBENCH_ROLE;      -- the runner
  CREATE ROLE IF NOT EXISTS SNOWBENCH_READER;    -- Grafana, read-only
  GRANT ROLE SNOWBENCH_ROLE TO ROLE SYSADMIN;
  GRANT ROLE SNOWBENCH_READER TO ROLE SYSADMIN;
  GRANT CREATE WAREHOUSE ON ACCOUNT TO ROLE SNOWBENCH_ROLE;     -- runner creates bench warehouses
  GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE_SAMPLE_DATA TO ROLE SNOWBENCH_ROLE;

  CREATE WAREHOUSE IF NOT EXISTS SNOWBENCH_CTRL_WH
    WITH WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE
    COMMENT = 'snowbench bookkeeping: metric lookups and result writes. Never benchmarked.';
  GRANT USAGE, OPERATE, MONITOR ON WAREHOUSE SNOWBENCH_CTRL_WH TO ROLE SNOWBENCH_ROLE;
  GRANT USAGE ON WAREHOUSE SNOWBENCH_CTRL_WH TO ROLE SNOWBENCH_READER;

  CREATE DATABASE IF NOT EXISTS SNOWBENCH;
  GRANT OWNERSHIP ON DATABASE SNOWBENCH TO ROLE SNOWBENCH_ROLE COPY CURRENT GRANTS;
  -- Grafana can read every table and view sql/01_results_schema.sql creates. Future grants
  -- need ACCOUNTADMIN (MANAGE GRANTS), so they're here rather than in that script.
  GRANT USAGE ON DATABASE SNOWBENCH TO ROLE SNOWBENCH_READER;
  GRANT USAGE ON FUTURE SCHEMAS IN DATABASE SNOWBENCH TO ROLE SNOWBENCH_READER;
  GRANT SELECT ON FUTURE TABLES IN DATABASE SNOWBENCH TO ROLE SNOWBENCH_READER;
  GRANT SELECT ON FUTURE VIEWS IN DATABASE SNOWBENCH TO ROLE SNOWBENCH_READER;

  -- ---- Runner user (key-pair auth; Snowflake no longer allows password-only logins) ----
  CREATE USER IF NOT EXISTS SNOWBENCH_RUNNER
    TYPE = SERVICE
    DEFAULT_ROLE = SNOWBENCH_ROLE
    DEFAULT_WAREHOUSE = SNOWBENCH_CTRL_WH;
  -- Set separately so a re-run fixes a user created earlier without a key, or with a
  -- different one.
  ALTER USER SNOWBENCH_RUNNER SET RSA_PUBLIC_KEY = 'MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtv3JEV2XLrb1pjlQhF1WhvLUyciharosUO50l0Hd6ddS7+c8T3eiG2hoEZyq0Hv/u3LkGP7TDng0r/m5LT1bclPyqX9KVcpqz99sw8aipWx5iyCsVcCxMiR8MODF8f65PXNDqlIgkOImB3aa6PenEFR/Oa0e+CDSeqJEEnpoCGB4fGCTrhmmed5YkQPbbRu13mB+Ge4MNfx1bjYia6yzm7nwjkcQHeImqnpD4VaWEBTnWF/4GgNs0x5oqVWvCn4EJbWjeCGgYmfKT0dQzuK/32WllEcd6ArQijSgmugxxdIMV6cwcqcvK85t5BugYzxiGaZxFyr1UDFrjFKJA6ZnPwIDAQAB';
  GRANT ROLE SNOWBENCH_ROLE TO USER SNOWBENCH_RUNNER;

  -- Optional: let your own Snowsight login use the runner role (to browse results). Use
  -- the exact name SELECT CURRENT_USER() shows; a lowercase name needs double quotes:
  -- GRANT ROLE SNOWBENCH_ROLE TO USER "your_login_name";

  -- ---- Grafana user (read-only) ----------------------------------------------------
  -- Created without a key; when the dashboards need it, run as ACCOUNTADMIN:
  --   ALTER USER SNOWBENCH_GRAFANA SET RSA_PUBLIC_KEY = '<grafana public key>';
  -- (python scripts/make_keypair.py grafana makes the pair.)
  CREATE USER IF NOT EXISTS SNOWBENCH_GRAFANA
    TYPE = SERVICE
    DEFAULT_ROLE = SNOWBENCH_READER
    DEFAULT_WAREHOUSE = SNOWBENCH_CTRL_WH;
  GRANT ROLE SNOWBENCH_READER TO USER SNOWBENCH_GRAFANA;

  RETURN 'snowbench setup done';
END;
$$;

-- Next: create the results tables with python scripts/run_sql.py sql/01_results_schema.sql
