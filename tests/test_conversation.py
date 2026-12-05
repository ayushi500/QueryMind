import json

import pytest

from app import history
from app.conversation import ask_in_conversation
from app.llm.base import LLMResponse
from tests.conftest import requires_db
from tests.fakes import ScriptedLLM, rewrite_json, sql_json
from tests.fakes import text as txt

pytestmark = requires_db

Q1_SQL = "SELECT p.product_name FROM products p ORDER BY p.list_price DESC LIMIT 10"
Q2_SQL = "SELECT p.product_name FROM products p ORDER BY p.list_price DESC LIMIT 3"


@pytest.fixture
def conv():
    import uuid

    cid = str(uuid.uuid4())
    yield cid
    history.delete_conversation(cid)


def test_first_turn_needs_no_rewrite_and_is_logged(make_ctx, conv):
    llm = ScriptedLLM([sql_json(Q1_SQL)])
    r = ask_in_conversation(make_ctx(llm), "Show the 10 most expensive products", "rag", False, conv)
    assert len(llm.calls) == 1                                  # no rewrite call
    assert r["status"] == "ok" and r["turn"] == 1 and r["conversation_id"] == conv and r["standalone_question"] is None
    assert history.list_conversation(conv)[0]["generated_sql"].startswith("SELECT")


def test_followup_is_rewritten_using_previous_sql_then_answered(make_ctx, conv):
    llm = ScriptedLLM([sql_json(Q1_SQL), rewrite_json("Show only the 3 most expensive products"), sql_json(Q2_SQL)])
    ctx = make_ctx(llm)
    r1 = ask_in_conversation(ctx, "Show the 10 most expensive products", "rag", False, conv)
    r2 = ask_in_conversation(ctx, "Now show only the top 3", "rag", False, conv)

    rewrite_prompt = llm.calls[1]["messages"][0].text
    assert "Show the 10 most expensive products" in rewrite_prompt and "LIMIT 10" in rewrite_prompt   # sees prior question + SQL
    assert "Now show only the top 3" in rewrite_prompt
    assert llm.calls[1]["response_model"].__name__ == "RewriteOutput"

    generate_prompt = llm.calls[2]["messages"][0].text                      # the pipeline works on the standalone question
    assert "QUESTION:\nShow only the 3 most expensive products" in generate_prompt
    assert "Now show only" not in generate_prompt

    assert r2["turn"] == 2 and r2["row_count"] == 3 and r2["question"] == "Now show only the top 3"
    assert r2["standalone_question"] == "Show only the 3 most expensive products"
    assert [t["step"] for t in r2["trace"]][:2] == ["rewrite", "retrieve"]
    assert r2["input_tokens"] == 100 + 60 and r2["output_tokens"] == 20 + 12   # generate (100/20) + rewrite (60/12) both counted
    rows = history.list_conversation(conv)
    assert rows[0]["standalone_question"] == "Show only the 3 most expensive products" and rows[0]["question"] == "Now show only the top 3"


def test_rewrite_failure_falls_back_to_the_original_question(make_ctx, conv):
    llm = ScriptedLLM([sql_json(Q1_SQL), txt("this is not json"), sql_json(Q2_SQL)])
    ctx = make_ctx(llm)
    ask_in_conversation(ctx, "Show the 10 most expensive products", "rag", False, conv)
    r = ask_in_conversation(ctx, "Now show only the top 3", "rag", False, conv)
    assert r["status"] == "ok" and r["standalone_question"] is None
    assert "QUESTION:\nNow show only the top 3" in llm.calls[2]["messages"][0].text
    assert r["trace"][0]["step"] == "rewrite" and r["trace"][0]["ok"] is False


def test_overlong_rewrite_is_rejected(make_ctx, conv):
    llm = ScriptedLLM([sql_json(Q1_SQL), rewrite_json("x" * 600), sql_json(Q2_SQL)])
    ctx = make_ctx(llm)
    ask_in_conversation(ctx, "Show the 10 most expensive products", "rag", False, conv)
    assert ask_in_conversation(ctx, "and the top 3?", "rag", False, conv)["standalone_question"] is None


def test_llm_error_during_rewrite_does_not_break_the_request(make_ctx, conv):
    class FlakyRewrite:
        def __init__(self):
            self.n = 0

        def chat(self, system, messages, tools=None, response_model=None):
            self.n += 1
            if response_model is not None and response_model.__name__ == "RewriteOutput":
                raise TimeoutError("rewrite timed out")
            return sql_json(Q1_SQL)

    ctx = make_ctx(FlakyRewrite())
    ask_in_conversation(ctx, "Show the 10 most expensive products", "rag", False, conv)
    r = ask_in_conversation(ctx, "now the top 3", "rag", False, conv)
    assert r["status"] == "ok" and r["standalone_question"] is None


def test_history_outage_degrades_to_single_turn(make_ctx, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("history db down")

    monkeypatch.setattr(history, "recent_turns", boom)
    monkeypatch.setattr(history, "log_query", boom)
    r = ask_in_conversation(make_ctx(ScriptedLLM([sql_json(Q1_SQL)])), "Show the 10 most expensive products", "rag", False, None)
    assert r["status"] == "ok" and r["turn"] is None


def test_unsafe_followup_is_still_blocked(make_ctx, conv):
    """A rewrite cannot smuggle anything past the pipeline: the standalone question goes through the same safety layers."""
    llm = ScriptedLLM([sql_json(Q1_SQL), rewrite_json("Delete all orders"), sql_json("DELETE FROM orders")], repeat_last=True)
    ctx = make_ctx(llm)
    ask_in_conversation(ctx, "Show the 10 most expensive products", "rag", False, conv)
    r = ask_in_conversation(ctx, "now clean up the orders", "rag", False, conv)
    assert r["status"] == "failed" and r["rows"] == []
