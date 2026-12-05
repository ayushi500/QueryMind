"""Security policy shared by the validator, the prompts and the DB grants (db/init/03_roles.sql).

Keep BLOCKED_COLUMNS in sync with the column-level GRANTs in 03_roles.sql: the validator rejects
these columns first, and Postgres would reject them again if the validator were ever bypassed.
"""

BLOCKED_COLUMNS: dict[str, set[str]] = {
    "customers": {"email", "phone", "password_hash"},
    "employees": {"salary", "email"},
}

ALLOWED_SCHEMAS = {"public"}

# Function names (lower-case) that are never allowed, plus prefixes.
FORBIDDEN_FUNCTIONS = {
    "set_config", "current_setting", "query_to_xml", "table_to_xml", "database_to_xml",
    "schema_to_xml", "xmlparse", "txid_current", "version",
}
FORBIDDEN_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink")
