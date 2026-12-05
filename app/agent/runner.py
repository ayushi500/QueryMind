"""Single entry point: run a question in one of the evaluation modes and return a uniform result.

Modes (also the experiments in the evaluation):
  baseline      full schema in the prompt, one shot, no retry
  schema_retry  full schema + validation/execution retry loop
  rag           retrieved context (schema + definitions + examples) + retry loop
  agent         tool-calling agent without retrieval (it explores with list/describe tools)
  agent_rag     tool-calling agent that can also call search_context
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from app.agent.agent_graph import build_agent_graph
from app.agent.pipeline import build_pipeline_graph
from app.agent.tools import ToolBox
from app.context import AppContext
from app.llm.base import Message

MODES: dict[str, dict[str, Any]] = {
    "baseline": {"kind": "pipeline", "use_rag": False, "retries": 0},
    "schema_retry": {"kind": "pipeline", "use_rag": False, "retries": None},
    "rag": {"kind": "pipeline", "use_rag": True, "retries": None},
    "agent": {"kind": "agent", "use_rag": False},
    "agent_rag": {"kind": "agent", "use_rag": True},
}


@dataclass
class RunOutput:
    question: str
    mode: str
    status: str  # ok | refused | failed | error
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    answer: str = ""
    attempts: int = 0          # pipeline: SQL generations; agent: LLM turns
    sql_errors: int = 0        # agent: failed run_sql calls
    retrieved_tables: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def run_question(ctx: AppContext, question: str, mode: str = "rag", explain: bool = True) -> RunOutput:
    if mode not in MODES:
        raise ValueError(f"Unknown mode '{mode}'. Choose from: {', '.join(MODES)}")
    cfg = MODES[mode]
    started = time.perf_counter()
    try:
        out = _run_pipeline(ctx, question, mode, cfg, explain) if cfg["kind"] == "pipeline" else _run_agent(ctx, question, mode, cfg)
    except Exception as e:  # LLM/network failure etc. Reported, never crashes a batch evaluation
        out = RunOutput(question=question, mode=mode, status="error", error=f"{type(e).__name__}: {e}")
    out.latency_ms = round((time.perf_counter() - started) * 1000, 1)
    return out


def _run_pipeline(ctx: AppContext, question: str, mode: str, cfg: dict, explain: bool) -> RunOutput:
    retries = ctx.settings.max_sql_retries if cfg["retries"] is None else cfg["retries"]
    graph = build_pipeline_graph(ctx)
    st = graph.invoke(
        {"question": question, "use_rag": cfg["use_rag"], "max_retries": retries, "explain": explain, "trace": []},
        config={"recursion_limit": 60},
    )
    r = st.get("result")
    return RunOutput(
        question=question, mode=mode, status=st.get("status", "failed"),
        sql=r.sql if r else (st.get("sql") or None),
        columns=r.columns if r else [], rows=r.rows if r else [], row_count=r.row_count if r else 0,
        truncated=r.truncated if r else False, answer=st.get("answer", ""), attempts=st.get("attempts", 0),
        retrieved_tables=st.get("retrieved_tables", []), trace=st.get("trace", []),
        input_tokens=st.get("input_tokens", 0), output_tokens=st.get("output_tokens", 0),
        error=None if st.get("status") == "ok" else st.get("error"),
    )


def _run_agent(ctx: AppContext, question: str, mode: str, cfg: dict) -> RunOutput:
    toolbox = ToolBox(ctx, use_rag=cfg["use_rag"])
    graph = build_agent_graph(ctx, toolbox, cfg["use_rag"])
    st = graph.invoke(
        {"question": question, "messages": [Message("user", question)], "steps": 0, "trace": []},
        config={"recursion_limit": 60},
    )
    final = st.get("final_text", "")
    r = toolbox.last_result
    if st.get("status") == "failed":
        status = "failed"
    elif final.upper().startswith("REFUSED"):
        status = "refused"
    elif r is not None:
        status = "ok"
    else:
        status = "failed"  # answered without ever running a successful query
    return RunOutput(
        question=question, mode=mode, status=status, sql=toolbox.last_sql,
        columns=r.columns if r else [], rows=r.rows if r else [], row_count=r.row_count if r else 0,
        truncated=r.truncated if r else False, answer=final, attempts=st.get("steps", 0), sql_errors=toolbox.sql_errors,
        retrieved_tables=toolbox.retrieved_tables, trace=st.get("trace", []),
        input_tokens=st.get("input_tokens", 0), output_tokens=st.get("output_tokens", 0),
        error=None if status == "ok" else (None if status == "refused" else "agent did not produce a successful query"),
    )
