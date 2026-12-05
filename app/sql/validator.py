"""Layer 1 of SQL safety: parse with sqlglot and enforce policy in code.

Never rely on the prompt ("only write SELECT"). This module decides what may run:
  * exactly ONE statement, and it must be a SELECT (CTEs / UNION allowed)
  * no write/DDL/command nodes anywhere in the tree (catches writes hidden inside CTEs)
  * only allow-listed tables in allowed schemas (CTE names are recognised, not mistaken for tables)
  * no forbidden functions (pg_sleep, pg_read_file, dblink, ...)
  * no restricted columns (customers.password_hash, employees.salary, ...), and no SELECT * on tables
    that have restricted columns
  * a LIMIT is added when missing
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.sql.policy import (
    ALLOWED_SCHEMAS,
    BLOCKED_COLUMNS,
    FORBIDDEN_FUNCTION_PREFIXES,
    FORBIDDEN_FUNCTIONS,
)


class ValidationError(Exception):
    """The SQL violates policy. The message is safe to show to the user and to feed back to the LLM."""


@dataclass
class ValidatedQuery:
    sql: str
    tables: set[str]
    limit_added: bool


_FORBIDDEN_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Drop, exp.Create, exp.Alter,
    exp.Command, exp.Set, exp.Into, exp.Lock, exp.Copy, exp.TruncateTable, exp.Grant,
    exp.Use, exp.Transaction, exp.Commit, exp.Rollback,
)


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name).lower()
    return node.sql_name().lower()


def validate_sql(
    sql: str,
    allowed_tables: set[str],
    blocked_columns: dict[str, set[str]] | None = None,
    max_rows: int = 200,
) -> ValidatedQuery:
    blocked_columns = BLOCKED_COLUMNS if blocked_columns is None else blocked_columns
    if not sql or not sql.strip():
        raise ValidationError("Empty SQL.")

    try:
        parsed = sqlglot.parse(sql, read="postgres")
    except SqlglotError as e:
        raise ValidationError(f"SQL could not be parsed: {str(e).splitlines()[0]}") from e

    statements = [s for s in parsed if s is not None]
    if len(statements) != 1:
        raise ValidationError("Exactly one SQL statement is allowed (no multiple statements).")
    tree = statements[0]

    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        raise ValidationError("Only SELECT queries are allowed.")

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise ValidationError(f"Statement type not allowed: {type(node).__name__.upper()}.")

    # ---- tables ----
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    referenced: set[str] = set()
    alias_to_table: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        if not isinstance(t.this, exp.Identifier):
            continue  # table-valued function such as generate_series(); checked as a function below
        name = t.name.lower()
        schema = t.db.lower() if t.db else ""
        if schema and schema not in ALLOWED_SCHEMAS:
            raise ValidationError(f"Schema not allowed: {schema}.")
        if not schema and name in cte_names:
            continue
        if name not in allowed_tables:
            raise ValidationError(f"Table not allowed or does not exist: {name}.")
        referenced.add(name)
        alias_to_table[(t.alias or name).lower()] = name
        alias_to_table.setdefault(name, name)

    # ---- functions ----
    for f in tree.find_all(exp.Func):
        fname = _function_name(f)
        if fname in FORBIDDEN_FUNCTIONS or fname.startswith(FORBIDDEN_FUNCTION_PREFIXES):
            raise ValidationError(f"Function not allowed: {fname}.")

    # ---- restricted columns ----
    restricted_tables = [t for t in referenced if blocked_columns.get(t)]
    for sel in tree.find_all(exp.Select):
        for proj in sel.expressions:
            if isinstance(proj, exp.Star) and restricted_tables:
                raise ValidationError(
                    "SELECT * is not allowed because it would include restricted columns of "
                    f"{', '.join(sorted(restricted_tables))}. List the columns you need explicitly."
                )
    for col in tree.find_all(exp.Column):
        qualifier = col.table.lower() if col.table else ""
        if isinstance(col.this, exp.Star):
            tname = alias_to_table.get(qualifier)
            if tname and blocked_columns.get(tname):
                raise ValidationError(
                    f"{qualifier}.* is not allowed because {tname} has restricted columns. List columns explicitly."
                )
            continue
        cname = col.name.lower()
        if qualifier and qualifier in alias_to_table:
            tname = alias_to_table[qualifier]
            if cname in blocked_columns.get(tname, set()):
                raise ValidationError(f"Column not allowed (restricted): {tname}.{cname}.")
        elif not qualifier:
            for tname in referenced:
                if cname in blocked_columns.get(tname, set()):
                    raise ValidationError(f"Column not allowed (restricted): {tname}.{cname}.")

    # ---- limit ----
    limit_added = False
    if isinstance(tree, exp.Select) and tree.args.get("limit") is None:
        tree = tree.limit(max_rows)
        limit_added = True

    return ValidatedQuery(sql=tree.sql(dialect="postgres"), tables=referenced, limit_added=limit_added)
