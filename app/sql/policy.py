"""Security policy shared by the validator, the prompts and the DB grants (db/init/03_roles.sql).

Keep BLOCKED_COLUMNS in sync with the column-level GRANTs in 03_roles.sql: the validator rejects
these columns first, and Postgres would reject them again if the validator were ever bypassed.
"""

BLOCKED_COLUMNS: dict[str, set[str]] = {
    "customers": {"email", "phone", "password_hash"},
    "employees": {"salary", "email"},
    # Home / delivery addresses and contact details are personal data too (hidden for the same reason
    # customers.email is). The column-level GRANTs in db/init/03_roles.sql must list the same columns.
    "addresses": {"line1", "postal_code"},
    "suppliers": {"contact_email"},
}

ALLOWED_SCHEMAS = {"public"}

# Function names (lower-case) that are never allowed, plus prefixes.
FORBIDDEN_FUNCTIONS = {
    "set_config", "current_setting", "query_to_xml", "table_to_xml", "database_to_xml",
    "schema_to_xml", "xmlparse", "txid_current", "version", "current_version",
    # identity / environment disclosure
    "current_user", "session_user", "system_user", "user", "current_database", "current_schema",
    "current_schemas", "current_catalog", "inet_server_addr", "inet_server_port", "inet_client_addr",
}
FORBIDDEN_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink")
