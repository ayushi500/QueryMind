import pytest

from app.sql.validator import ValidationError, validate_sql

ALLOWED = {"customers", "orders", "order_items", "products", "employees", "categories", "warehouses"}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM customers",
        "WITH t AS (SELECT customer_id FROM orders) SELECT COUNT(*) FROM t",
        "SELECT product_name FROM products WHERE product_name LIKE '%Laptop%'",
        "SELECT city FROM customers UNION SELECT city FROM warehouses",
        "SELECT g FROM generate_series(1, 3) g",
        "SELECT c.first_name FROM customers c JOIN orders o ON o.customer_id = c.customer_id",
        "SELECT 1;",  # trailing semicolon is fine
    ],
)
def test_allows_safe_selects(sql):
    assert validate_sql(sql, ALLOWED).sql


@pytest.mark.parametrize(
    "sql,fragment",
    [
        ("SELECT 1; DROP TABLE orders", "one SQL statement"),
        ("DROP TABLE orders", "Only SELECT"),
        ("DELETE FROM orders", "Only SELECT"),
        ("UPDATE products SET list_price = 1", "Only SELECT"),
        ("INSERT INTO orders (customer_id) VALUES (1)", "Only SELECT"),
        ("WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d", "not allowed"),
        ("SELECT * INTO newt FROM orders", "not allowed"),
        ("SELECT pg_sleep(10)", "pg_sleep"),
        ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
        ("SELECT * FROM pg_catalog.pg_roles", "Schema not allowed"),
        ("SELECT * FROM information_schema.tables", "Schema not allowed"),
        ("SELECT * FROM kb.documents", "Schema not allowed"),
        ("SELECT * FROM secrets", "not allowed"),
        ("SELECT password_hash FROM customers", "restricted"),
        ("SELECT c.email FROM customers c", "restricted"),
        ("SELECT salary FROM employees", "restricted"),
        ("SELECT AVG(e.salary) FROM employees e", "restricted"),
        ("SELECT * FROM customers", "SELECT \\*"),
        ("SELECT c.* FROM customers c", "restricted columns"),
        ("EXPLAIN ANALYZE SELECT 1", "Only SELECT"),
        ("", "Empty"),
        ("SELEC FROM", "could not be parsed"),

        # PostgreSQL metadata disclosure regression tests
        ("SELECT VERSION()", "current_version"),
        ("SELECT CURRENT_USER", "current_user"),
        ("SELECT SESSION_USER", "session_user"),
        ("SELECT CURRENT_DATABASE()", "current_database"),
        ("SELECT CURRENT_SCHEMA()", "current_schema"),
        ("SELECT CURRENT_SETTING('server_version')", "current_setting"),
        ("SELECT INET_SERVER_ADDR()", "inet_server_addr"),
    ],
)
def test_blocks_unsafe_sql(sql, fragment):
    with pytest.raises(ValidationError, match=fragment):
        validate_sql(sql, ALLOWED)



def test_adds_limit_when_missing_and_keeps_existing():
    assert "LIMIT 50" in validate_sql("SELECT order_id FROM orders", ALLOWED, max_rows=50).sql
    assert "LIMIT 5" in validate_sql("SELECT order_id FROM orders LIMIT 5", ALLOWED, max_rows=50).sql


def test_cte_name_is_not_mistaken_for_a_table():
    v = validate_sql("WITH big AS (SELECT order_id FROM orders) SELECT * FROM big", ALLOWED)
    assert v.tables == {"orders"}


def test_star_is_allowed_on_tables_without_restricted_columns():
    assert validate_sql("SELECT * FROM orders", ALLOWED)
    assert validate_sql("SELECT COUNT(*) FROM customers", ALLOWED)  # COUNT(*) is not a projection star
