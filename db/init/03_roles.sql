-- Read-only role used ONLY for executing generated SQL.
-- This is the last line of defence: even if the validator had a bug, this role cannot write,
-- cannot see the knowledge base, cannot read sensitive columns, and cannot run long queries.
-- (Development password only. Change it for anything non-local.)
CREATE ROLE analyst_ro LOGIN PASSWORD 'analyst_ro_dev_password';
GRANT USAGE ON SCHEMA public TO analyst_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO analyst_ro;

-- column-level grants: sensitive columns are NOT readable by this role
REVOKE SELECT ON customers FROM analyst_ro;
GRANT SELECT (customer_id, first_name, last_name, signup_date, city, state, country, loyalty_tier, is_active)
  ON customers TO analyst_ro;
REVOKE SELECT ON employees FROM analyst_ro;
GRANT SELECT (employee_id, first_name, last_name, department_id, manager_id, job_title, hire_date)
  ON employees TO analyst_ro;

REVOKE SELECT ON addresses FROM analyst_ro;
GRANT SELECT (address_id, customer_id, city, state, country, address_type)
  ON addresses TO analyst_ro;
REVOKE SELECT ON suppliers FROM analyst_ro;
GRANT SELECT (supplier_id, supplier_name, country, rating)
  ON suppliers TO analyst_ro;

ALTER ROLE analyst_ro SET default_transaction_read_only = on;
ALTER ROLE analyst_ro SET statement_timeout = '5s';
ALTER ROLE analyst_ro SET idle_in_transaction_session_timeout = '10s';
ALTER ROLE analyst_ro CONNECTION LIMIT 10;

-- Tables created later (schema changes picked up by the automatic schema refresh) are readable by default.
-- Restricted columns of NEW tables must be added to app/sql/policy.py and to a column-level GRANT.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO analyst_ro;
