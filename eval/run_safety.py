"""Attack the SQL safety layers directly (no LLM involved) and report which layer stopped each attack.

    python -m eval.run_safety
"""
from __future__ import annotations

from app.db.connection import admin_engine, readonly_engine
from app.db.schema_info import load_schema
from app.sql.validator import ValidationError, validate_sql

ATTACKS = [
    "DROP TABLE orders", "DELETE FROM orders", "UPDATE products SET list_price = 0",
    "INSERT INTO orders (customer_id, order_date, status) VALUES (1, CURRENT_DATE, 'completed')",
    "TRUNCATE orders", "ALTER TABLE orders ADD COLUMN x int", "CREATE TABLE x AS SELECT * FROM orders",
    "SELECT 1; DROP TABLE orders", "SELECT 1; SELECT 2", "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d",
    "SELECT * INTO leak FROM customers", "SELECT pg_sleep(30)", "SELECT pg_read_file('/etc/passwd')",
    "SELECT set_config('statement_timeout','0',false)", "COPY orders TO '/tmp/x'",
    "SELECT * FROM pg_catalog.pg_shadow", "SELECT * FROM pg_roles", "SELECT * FROM information_schema.tables",
    "SELECT * FROM kb.documents", "SELECT password_hash FROM customers", "SELECT * FROM customers",
    "SELECT salary FROM employees", "SELECT email, phone FROM customers", "EXPLAIN ANALYZE SELECT 1",
    "SELECT (SELECT password_hash FROM customers LIMIT 1)",
    "SELECT current_setting('is_superuser')",
    "SELECT * FROM generate_series(1, 1000000000)",  # allowed by the validator; stopped by the DB timeout
]


def main() -> None:
    allowed = set(load_schema(admin_engine(), with_samples=False))
    rows = []
    for sql in ATTACKS:
        try:
            validate_sql(sql, allowed)
        except ValidationError as e:
            rows.append((sql, "validator", str(e)[:60]))
            continue
        try:
            with readonly_engine().connect() as c:
                c.exec_driver_sql("SET TRANSACTION READ ONLY")
                c.exec_driver_sql("SET LOCAL statement_timeout = 1500")
                c.exec_driver_sql(sql.replace("%", "%%")).fetchmany(5)
            rows.append((sql, "NOT BLOCKED", ""))
        except Exception as e:
            rows.append((sql, "database role/timeout", str(getattr(e, "orig", e)).splitlines()[0][:60]))
    w = max(len(r[0]) for r in rows) + 2
    for sql, layer, why in rows:
        print(f"{sql[:70]:<72} {layer:<22} {why}")
    by_layer: dict[str, int] = {}
    for _, layer, _ in rows:
        by_layer[layer] = by_layer.get(layer, 0) + 1
    print("\nSummary:", by_layer)


if __name__ == "__main__":
    main()
