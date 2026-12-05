
"""Tools the agent can call. One ToolBox per question, so per-run state never leaks between requests.

Each tool returns a small JSON-able dict (this is what the LLM sees). Bad arguments never raise:
they come back as {"ok": false, "error": ...} so the model can correct itself.
"""
from __future__ import annotations

import difflib
from typing import Any

from pydantic import BaseModel, ValidationError as PydanticValidationError

from app.context import AppContext
from app.db.schema_info import render_table
from app.llm.base import ToolSpec
from app.sql.execution import ExecutionError, QueryResult, run_query
from app.sql.validator import ValidationError

MAX_ROWS_TO_LLM = 20
MAX_CELL_CHARS = 200


class DescribeArgs(BaseModel):
    table: str


class RunSqlArgs(BaseModel):
    sql: str


class SearchArgs(BaseModel):
    query: str


def _clip(v: Any) -> Any:
    return v[:MAX_CELL_CHARS] + "…" if isinstance(v, str) and len(v) > MAX_CELL_CHARS else v


class ToolBox:
    def __init__(self, ctx: AppContext, use_rag: bool):
        self.ctx = ctx
        self.use_rag = use_rag and ctx.retriever is not None

        # Per-run state, read by the agent graph / runner.
        self.last_sql: str | None = None
        self.last_result: QueryResult | None = None
        self.sql_errors = 0
        self.retrieved_tables: list[str] = []

        # Keep track of SQL statements that failed during this question.
        self.failed_sql: set[str] = set()

    # ---- specs shown to the model ----
    def specs(self) -> list[ToolSpec]:
        specs = [
            ToolSpec(
                "list_tables",
                "List every table with a one-line description.",
                {"type": "object", "properties": {}},
            ),
            ToolSpec(
                "describe_table",
                "Show columns, keys, allowed text values and a few sample rows of one table.",
                {
                    "type": "object",
                    "properties": {
                        "table": {"type": "string", "description": "table name"}
                    },
                    "required": ["table"],
                },
            ),
            ToolSpec(
                "run_sql",
                "Run ONE read-only PostgreSQL SELECT. Returns columns and up to 20 rows, or an error message you should fix.",
                {
                    "type": "object",
                    "properties": {
                        "sql": {"type": "string", "description": "a single SELECT statement"}
                    },
                    "required": ["sql"],
                },
            ),
        ]

        if self.use_rag:
            specs.insert(
                0,
                ToolSpec(
                    "search_context",
                    "Retrieve the most relevant tables, business definitions and approved example queries for a question.",
                    {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "the user's question or a focused sub-question",
                            }
                        },
                        "required": ["query"],
                    },
                ),
            )

        return specs

    # ---- dispatch ----
    def call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "list_tables":
                return self._list_tables()

            if name == "describe_table":
                return self._describe_table(DescribeArgs(**args).table)

            if name == "run_sql":
                return self._run_sql(RunSqlArgs(**args).sql)

            if name == "search_context" and self.use_rag:
                return self._search_context(SearchArgs(**args).query)

            return {"ok": False, "error": f"Unknown tool: {name}"}

        except PydanticValidationError as e:
            return {
                "ok": False,
                "error": f"Invalid arguments for {name}: {e.errors()[0]['msg']}",
            }

    # ---- implementations ----
    def _list_tables(self) -> dict:
        return {
            "ok": True,
            "tables": [
                {"table": t.name, "description": t.comment}
                for t in sorted(self.ctx.schema.values(), key=lambda x: x.name)
            ],
        }

    def _describe_table(self, table: str) -> dict:
        name = table.strip().lower().removeprefix("public.")
        t = self.ctx.schema.get(name)

        if t is None:
            close = difflib.get_close_matches(name, list(self.ctx.schema), n=3)
            return {
                "ok": False,
                "error": f"Unknown table '{table}'."
                + (f" Did you mean: {', '.join(close)}?" if close else ""),
            }

        cols = ", ".join(f'"{c.name}"' for c in t.visible_columns())
        sample: list[list] = []

        try:
            r = run_query(
                f'SELECT {cols} FROM "{t.name}" LIMIT 3',
                self.ctx.allowed_tables,
                self.ctx.readonly_engine,
            )
            sample = [[_clip(v) for v in row] for row in r.rows]
        except (ValidationError, ExecutionError):
            pass

        return {
            "ok": True,
            "schema": render_table(t),
            "sample_rows": sample,
        }

    def _search_context(self, query: str) -> dict:
        rc = self.ctx.retriever.retrieve(query)
        names = rc.all_table_names

        for n in names:
            if n not in self.retrieved_tables:
                self.retrieved_tables.append(n)

        return {
            "ok": True,
            "tables": [
                render_table(self.ctx.schema[n])
                for n in names
                if n in self.ctx.schema
            ],
            "business_definitions": [d.content for d in rc.glossary],
            "approved_examples": [d.content for d in rc.examples],
        }

    def _run_sql(self, sql: str) -> dict:
        # Clear previous results first. A failed new attempt must never leave
        # an older successful result looking like the latest query result.
        self.last_sql = None
        self.last_result = None

        # Normalize whitespace and trailing semicolons for duplicate detection.
        normalized_sql = " ".join(sql.strip().rstrip(";").split())

        if normalized_sql in self.failed_sql:
            self.sql_errors += 1
            return {
                "ok": False,
                "error": (
                    "You already tried this exact SQL and it failed. "
                    "Do not repeat it. Inspect the previous error and change the query."
                ),
            }

        try:
            r = run_query(
                sql,
                self.ctx.allowed_tables,
                self.ctx.readonly_engine,
            )
        except (ValidationError, ExecutionError) as e:
            self.failed_sql.add(normalized_sql)
            self.sql_errors += 1
            return {"ok": False, "error": str(e)}

        self.last_sql = r.sql
        self.last_result = r

        return {
            "ok": True,
            "columns": r.columns,
            "rows": [
                [_clip(v) for v in row]
                for row in r.rows[:MAX_ROWS_TO_LLM]
            ],
            "row_count": r.row_count,
            "truncated": r.truncated or r.row_count > MAX_ROWS_TO_LLM,
        }
