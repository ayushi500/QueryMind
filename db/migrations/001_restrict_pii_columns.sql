-- For databases created BEFORE addresses.line1/postal_code and suppliers.contact_email became restricted.
-- A fresh `docker compose up` already applies this through db/init/03_roles.sql (the init scripts only run
-- on the first start of an empty volume), so existing databases need this one-off migration:
--   docker compose exec -T db psql -U postgres -d shop < db/migrations/001_restrict_pii_columns.sql
REVOKE SELECT ON addresses FROM analyst_ro;
GRANT SELECT (address_id, customer_id, city, state, country, address_type) ON addresses TO analyst_ro;
REVOKE SELECT ON suppliers FROM analyst_ro;
GRANT SELECT (supplier_id, supplier_name, country, rating) ON suppliers TO analyst_ro;
