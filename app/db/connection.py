"""Two engines on purpose: an admin engine and a read-only engine.

Generated SQL is only ever run on the read-only engine. Its Postgres role has SELECT-only
grants, no access to the kb schema, no access to sensitive columns, and a statement timeout.
"""
from functools import lru_cache

from sqlalchemy import Engine, create_engine

from app.config import get_settings


@lru_cache
def admin_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def readonly_engine() -> Engine:
    s = get_settings()
    return create_engine(
        s.readonly_database_url,
        pool_pre_ping=True,
        # belt and braces: also set per-connection, not only on the role
        connect_args={
            "options": f"-c default_transaction_read_only=on -c statement_timeout={s.statement_timeout_ms}"
        },
    )
