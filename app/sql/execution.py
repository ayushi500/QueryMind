"""Layer 2 of SQL safety: run validated SQL on the read-only connection with limits."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from app.config import get_settings
from app.sql.validator import ValidationError, validate_sql


class ExecutionError(Exception):
    """The database rejected or failed the query. Message is safe to feed back to the LLM."""


@dataclass
class QueryResult:
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float
    tables: set[str] = field(default_factory=set)


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, memoryview)):
        return "<binary>"
    return v


def run_query(
    sql: str,
    allowed_tables: set[str],
    engine: Engine | None = None,
    max_rows: int | None = None,
    timeout_ms: int | None = None,
) -> QueryResult:
    """validate -> execute (read-only, timeout, row cap). Raises ValidationError / ExecutionError."""
    from app.db.connection import readonly_engine

    s = get_settings()
    engine = engine or readonly_engine()
    max_rows = max_rows or s.max_rows
    timeout_ms = timeout_ms or s.statement_timeout_ms

    # inject LIMIT max_rows+1 so we can tell whether the result was cut off (we return max_rows, flag truncated)
    vq = validate_sql(sql, allowed_tables, max_rows=max_rows + 1)  # raises ValidationError

    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            # must be the first statement of the transaction
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            conn.exec_driver_sql(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
            # psycopg treats '%' as a placeholder marker even without parameters, so escape it
            # (otherwise every LIKE '%x%' query would fail).
            result = conn.exec_driver_sql(vq.sql.replace("%", "%%"))
            columns = list(result.keys())
            fetched = result.fetchmany(max_rows + 1)
            conn.rollback()
    except DBAPIError as e:
        msg = str(e.orig).strip().splitlines()[0] if e.orig else str(e)
        if "statement timeout" in msg or "canceling statement" in msg:
            msg = f"Query exceeded the {timeout_ms / 1000:.0f}s time limit. Make it cheaper (filter earlier, avoid cross joins)."
        raise ExecutionError(msg) from e

    truncated = len(fetched) > max_rows
    rows = [[_jsonable(v) for v in row] for row in fetched[:max_rows]]
    return QueryResult(
        sql=vq.sql, columns=columns, rows=rows, row_count=len(rows), truncated=truncated,
        elapsed_ms=(time.perf_counter() - started) * 1000, tables=vq.tables,
    )


__all__ = ["run_query", "QueryResult", "ExecutionError", "ValidationError"]
