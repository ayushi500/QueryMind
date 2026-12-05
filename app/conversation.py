"""Follow-up questions: rewrite a context-dependent question into a standalone one, then run the normal pipeline.

Why rewriting instead of stuffing the history into the SQL prompt?
  * retrieval (RAG) must search with a complete question: "now only the top 5" retrieves nothing useful on its own
  * the same pipeline/agent code runs unchanged, so safety and evaluation are unchanged
  * the standalone question is stored and shown to the user ("interpreted as ..."), so it is easy to debug
If rewriting fails for any reason we fall back to the original question, so a follow-up never breaks the request.
"""
from __future__ import annotations

import logging
import time
import uuid

from app import history
from app.agent.runner import RunOutput, run_question
from app.context import AppContext
from app.llm.base import Message
from app.llm.prompts import RewriteOutput, rewrite_system_prompt, rewrite_user_prompt

log = logging.getLogger(__name__)
MAX_STANDALONE_CHARS = 500


def rewrite_followup(ctx: AppContext, question: str, turns: list[dict]) -> tuple[str, dict]:
    """Return (standalone_question, info). info = {input_tokens, output_tokens, ms, ok}."""
    info = {"input_tokens": 0, "output_tokens": 0, "ms": 0.0, "ok": False}
    started = time.perf_counter()
    try:
        resp = ctx.llm.chat(rewrite_system_prompt(), [Message("user", rewrite_user_prompt(question, turns))], response_model=RewriteOutput)
        info["input_tokens"], info["output_tokens"] = resp.input_tokens, resp.output_tokens
        standalone = RewriteOutput.model_validate_json(resp.text or "").standalone_question.strip()
        if standalone and len(standalone) <= MAX_STANDALONE_CHARS:
            info["ok"] = True
            return standalone, info | {"ms": round((time.perf_counter() - started) * 1000, 1)}
    except Exception as e:  # never fail the user's request because the rewrite failed
        log.warning("follow-up rewrite failed, using the original question: %s", e)
    info["ms"] = round((time.perf_counter() - started) * 1000, 1)
    return question, info


def ask_in_conversation(
    ctx: AppContext, question: str, mode: str = "rag", explain: bool = True, conversation_id: str | None = None
) -> dict:
    """Answer a question inside a conversation and log the turn. Returns an AskResponse-shaped dict."""
    conversation_id = conversation_id or str(uuid.uuid4())

    try:
        turns = history.recent_turns(conversation_id, ctx.settings.history_context_turns)
    except Exception as e:  # history DB problem: degrade to a single-turn answer
        log.warning("could not load conversation history: %s", e)
        turns = []

    rewrite_info = None
    standalone = question
    if turns:
        standalone, rewrite_info = rewrite_followup(ctx, question, turns)

    out: RunOutput = run_question(ctx, standalone, mode, explain)

    trace = list(out.trace)
    if rewrite_info is not None:
        trace.insert(0, {"step": "rewrite", "ok": rewrite_info["ok"], "original": question, "standalone": standalone, "ms": rewrite_info["ms"]})
        out.input_tokens += rewrite_info["input_tokens"]
        out.output_tokens += rewrite_info["output_tokens"]
        out.latency_ms = round(out.latency_ms + rewrite_info["ms"], 1)
    out.trace = trace

    turn = None
    try:
        turn = history.log_query(conversation_id, question, standalone if standalone != question else None, mode, out)
    except Exception as e:
        log.warning("could not log query history: %s", e)

    result = out.to_dict()
    result.update(question=question, standalone_question=standalone if standalone != question else None,
                  conversation_id=conversation_id, turn=turn)
    return result
