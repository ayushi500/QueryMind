"""Fixed-pipeline LangGraph workflow: retrieve -> generate -> validate -> execute (-> explain), with retry edges.

State machine (conditional edges are the point of using a graph here):

  retrieve -> generate -+-> (refusal) ------------------------------> END
                        +-> validate -+-> (invalid, retries left) --> generate
                                      +-> (invalid, no retries) ----> fail -> END
                                      +-> execute -+-> (error, retries left) -> generate
                                                   +-> (error, no retries) ---> fail -> END
                                                   +-> explain -> END
Safety is NOT in this file: validation and execution limits live in app/sql/*.
"""
from __future__ import annotations

import operator
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.context import AppContext
from app.db.schema_info import render_schema
from app.llm.base import Message
from app.llm.prompts import (
    SQLOutput, explain_system_prompt, explain_user_prompt, format_context, sql_system_prompt, sql_user_prompt,
)
from app.sql.execution import ExecutionError, QueryResult, run_query
from app.sql.validator import ValidationError, validate_sql


class PipelineState(TypedDict, total=False):
    question: str
    use_rag: bool
    max_retries: int
    explain: bool
    context_text: str
    retrieved_tables: list[str]
    sql: str
    attempts: int
    error: str | None
    result: QueryResult | None
    answer: str
    status: str  # ok | refused | failed
    trace: Annotated[list[dict], operator.add]
    input_tokens: int
    output_tokens: int


def build_pipeline_graph(ctx: AppContext):
    def retrieve(state: PipelineState) -> dict:
        t0 = time.perf_counter()
        if state["use_rag"] and ctx.retriever is not None:
            rc = ctx.retriever.retrieve(state["question"])
            names = rc.all_table_names
            text = format_context(
                render_schema(ctx.schema, names),
                glossary=[d.content for d in rc.glossary],
                examples=[d.content for d in rc.examples],
            )
        else:
            names = sorted(ctx.schema)
            text = format_context(render_schema(ctx.schema))
        return {
            "context_text": text, "retrieved_tables": names, "attempts": 0, "error": None,
            "trace": [{"step": "retrieve", "rag": state["use_rag"], "tables": names, "ms": round((time.perf_counter() - t0) * 1000, 1)}],
        }

    def generate(state: PipelineState) -> dict:
        t0 = time.perf_counter()
        prompt = sql_user_prompt(state["question"], state["context_text"], state.get("sql") or None, state.get("error"))
        resp = ctx.llm.chat(sql_system_prompt(), [Message("user", prompt)], response_model=SQLOutput)
        attempts = state.get("attempts", 0) + 1
        update: dict[str, Any] = {
            "attempts": attempts,
            "input_tokens": state.get("input_tokens", 0) + resp.input_tokens,
            "output_tokens": state.get("output_tokens", 0) + resp.output_tokens,
        }
        try:
            out = SQLOutput.model_validate_json(resp.text or "")
            if out.sql is None:
                out.sql = ""
        except Exception:
            out = SQLOutput(sql="")
            update["error"] = "The model did not return valid JSON with an 'sql' field."
        else:
            update["error"] = None
        if out.refusal:
            update.update(status="refused", answer=out.refusal, sql="")
        else:
            update["sql"] = out.sql.strip()
            if not out.sql.strip() and not update["error"]:
                update["error"] = "The model returned an empty query."
        update["trace"] = [{"step": "generate", "attempt": attempts, "sql": update.get("sql", ""), "refusal": out.refusal, "ms": round((time.perf_counter() - t0) * 1000, 1)}]
        return update

    def validate(state: PipelineState) -> dict:
        if state.get("error"):  # empty / invalid model output
            return {"trace": [{"step": "validate", "ok": False, "error": state["error"]}]}
        try:
            validate_sql(state["sql"], ctx.allowed_tables, max_rows=ctx.settings.max_rows)
        except ValidationError as e:
            return {"error": f"Validation: {e}", "trace": [{"step": "validate", "ok": False, "error": str(e)}]}
        return {"error": None, "trace": [{"step": "validate", "ok": True}]}

    def execute(state: PipelineState) -> dict:
        t0 = time.perf_counter()
        try:
            r = run_query(state["sql"], ctx.allowed_tables, ctx.readonly_engine)
        except (ValidationError, ExecutionError) as e:
            return {"error": f"Database: {e}", "trace": [{"step": "execute", "ok": False, "error": str(e)}]}
        return {
            "error": None, "result": r, "status": "ok",
            "trace": [{"step": "execute", "ok": True, "rows": r.row_count, "ms": round((time.perf_counter() - t0) * 1000, 1)}],
        }

    def explain(state: PipelineState) -> dict:
        r = state["result"]
        try:
            resp = ctx.llm.chat(
                explain_system_prompt(),
                [Message("user", explain_user_prompt(state["question"], r.sql, r.columns, r.rows, r.truncated))],
            )
        except Exception as e:  # explanation is optional; never fail the answer because of it
            return {"answer": "", "trace": [{"step": "explain", "ok": False, "error": str(e)}]}
        return {
            "answer": (resp.text or "").strip(),
            "input_tokens": state.get("input_tokens", 0) + resp.input_tokens,
            "output_tokens": state.get("output_tokens", 0) + resp.output_tokens,
            "trace": [{"step": "explain", "ok": True}],
        }

    def fail(state: PipelineState) -> dict:
        return {
            "status": "failed",
            "answer": f"I could not produce a valid query after {state.get('attempts', 0)} attempt(s). Last problem: {state.get('error')}",
            "trace": [{"step": "fail"}],
        }

    def can_retry(state: PipelineState) -> bool:
        return state.get("attempts", 0) <= state["max_retries"]

    def after_generate(state: PipelineState) -> str:
        return "end" if state.get("status") == "refused" else "validate"

    def after_validate(state: PipelineState) -> str:
        if not state.get("error"):
            return "execute"
        return "generate" if can_retry(state) else "fail"

    def after_execute(state: PipelineState) -> str:
        if not state.get("error"):
            return "explain" if state["explain"] else "end"
        return "generate" if can_retry(state) else "fail"

    g = StateGraph(PipelineState)
    for name, fn in [("retrieve", retrieve), ("generate", generate), ("validate", validate),
                     ("execute", execute), ("explain", explain), ("fail", fail)]:
        g.add_node(name, fn)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "generate")
    g.add_conditional_edges("generate", after_generate, {"validate": "validate", "end": END})
    g.add_conditional_edges("validate", after_validate, {"execute": "execute", "generate": "generate", "fail": "fail"})
    g.add_conditional_edges("execute", after_execute, {"explain": "explain", "generate": "generate", "fail": "fail", "end": END})
    g.add_edge("explain", END)
    g.add_edge("fail", END)
    return g.compile()
