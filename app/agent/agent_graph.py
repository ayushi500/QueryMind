
"""Tool-calling agent as a LangGraph loop: agent <-> tools, with a hard step limit.

After the first successful SQL execution, tools are disabled and the model
must produce its final answer from the returned result.
"""
from __future__ import annotations

import operator
import time
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agent.tools import ToolBox
from app.context import AppContext
from app.llm.base import Message
from app.llm.prompts import agent_system_prompt


class AgentState(TypedDict, total=False):
    question: str
    messages: list[Message]
    steps: int
    final_text: str
    status: str  # ok | refused | failed
    trace: Annotated[list[dict], operator.add]
    input_tokens: int
    output_tokens: int


def build_agent_graph(ctx: AppContext, toolbox: ToolBox, use_rag: bool):
    system = agent_system_prompt(toolbox.use_rag)
    specs = toolbox.specs()

    def agent(state: AgentState) -> dict:
        t0 = time.perf_counter()

        # Once SQL has succeeded, the model gets no tools. Its only job is
        # to explain the result already returned by PostgreSQL.
        available_tools = None if toolbox.last_result is not None else specs

        resp = ctx.llm.chat(system, state["messages"], tools=available_tools)
        steps = state.get("steps", 0) + 1

        msg = Message(
            "assistant",
            text=resp.text,
            tool_calls=resp.tool_calls,
            raw=resp.raw,
        )

        update: dict = {
            "messages": state["messages"] + [msg],
            "steps": steps,
            "input_tokens": state.get("input_tokens", 0) + resp.input_tokens,
            "output_tokens": state.get("output_tokens", 0) + resp.output_tokens,
            "trace": [{
                "step": "agent",
                "n": steps,
                "tool_calls": [c.name for c in resp.tool_calls],
                "tools_enabled": available_tools is not None,
                "ms": round((time.perf_counter() - t0) * 1000, 1),
            }],
        }

        if not resp.tool_calls:
            update["final_text"] = (resp.text or "").strip()

        # A provider should return plain text when no tools are offered. If it asks for another tool call
        # anyway, do NOT throw away the query that already succeeded: the result is real and validated.
        # Finish the run with a plain fallback sentence and record what happened in the trace.
        elif toolbox.last_result is not None:
            r = toolbox.last_result
            update["final_text"] = (
                f"The query succeeded and returned {r.row_count} row(s)"
                f"{' (truncated)' if r.truncated else ''}. See the result table; "
                "the model did not write an explanation."
            )
            update["trace"][0]["note"] = "tool call ignored: a query had already succeeded"

        return update

    def tools(state: AgentState) -> dict:
        last = state["messages"][-1]
        new_msgs: list[Message] = []
        events: list[dict] = []

        for tc in last.tool_calls:
            t0 = time.perf_counter()

            # If an earlier call in this same model turn already executed
            # SQL successfully, do not execute any more tools.
            if toolbox.last_result is not None:
                result = {
                    "ok": False,
                    "error": (
                        "A SQL query has already succeeded. "
                        "Do not call more tools; provide the final answer "
                        "using the successful query result."
                    ),
                }
            else:
                result = toolbox.call(tc.name, tc.args)

            new_msgs.append(
                Message("tool", tool_name=tc.name, tool_result=result)
            )
            events.append({
                "step": "tool",
                "name": tc.name,
                "args": {
                    k: (v[:300] if isinstance(v, str) else v)
                    for k, v in tc.args.items()
                },
                "ok": bool(result.get("ok")),
                "error": result.get("error"),
                "ms": round((time.perf_counter() - t0) * 1000, 1),
            })

        return {
            "messages": state["messages"] + new_msgs,
            "trace": events,
        }

    def limit(state: AgentState) -> dict:
        return {
            "status": "failed",
            "final_text": "Step limit reached before the agent produced an answer.",
            "trace": [{"step": "limit"}],
        }

    def after_agent(state: AgentState) -> str:
        if state.get("status") == "failed" or state.get("final_text"):
            return "end"

        if not state["messages"][-1].tool_calls:
            return "end"

        return "limit" if state["steps"] >= ctx.settings.max_agent_steps else "tools"

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent)
    graph.add_node("tools", tools)
    graph.add_node("limit", limit)

    graph.add_edge(START, "agent")
    graph.add_conditional_edges(
        "agent",
        after_agent,
        {"tools": "tools", "limit": "limit", "end": END},
    )
    graph.add_edge("tools", "agent")
    graph.add_edge("limit", END)

    return graph.compile()
