import uuid

import pytest
from sqlalchemy import text

from app import history
from app.agent.runner import RunOutput
from app.db.connection import admin_engine, readonly_engine
from tests.conftest import requires_db

pytestmark = requires_db


def out(status="ok", sql="SELECT 1", rows=3):
    return RunOutput(question="q", mode="rag", status=status, sql=sql, row_count=rows, answer="three rows", attempts=2,
                     input_tokens=100, output_tokens=20, latency_ms=123.4, retrieved_tables=["orders", "products"])


def test_log_and_read_back_turns_in_order():
    cid = str(uuid.uuid4())
    try:
        assert history.log_query(cid, "How many orders?", None, "rag", out()) == 1
        assert history.log_query(cid, "Only completed ones", "How many completed orders?", "rag", out(sql="SELECT 2")) == 2
        assert history.log_query(cid, "bad", None, "baseline", out(status="failed", sql=None, rows=0)) == 3

        newest_first = history.list_conversation(cid)
        assert [t["turn"] for t in newest_first] == [3, 2, 1]
        assert newest_first[1]["standalone_question"] == "How many completed orders?"
        assert newest_first[0]["status"] == "failed" and newest_first[0]["generated_sql"] is None
        assert newest_first[2]["retrieved_tables"] == ["orders", "products"] and newest_first[2]["created_at"]

        oldest_first = history.recent_turns(cid, limit=2)       # what the rewriter reads: last 2, oldest first
        assert [t["turn"] for t in oldest_first] == [2, 3]
        assert any(t["conversation_id"] == cid for t in history.list_recent(100))
    finally:
        history.delete_conversation(cid)


def test_conversations_are_isolated_and_delete_cascades():
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        history.log_query(a, "from a", None, "rag", out())
        history.log_query(b, "from b", None, "rag", out())
        assert [t["question"] for t in history.list_conversation(a)] == ["from a"]
        assert history.delete_conversation(a) is True and history.list_conversation(a) == []
        assert history.delete_conversation(a) is False          # already gone
        assert len(history.list_conversation(b)) == 1
    finally:
        history.delete_conversation(a)
        history.delete_conversation(b)


def test_result_rows_are_not_stored():
    with admin_engine().connect() as c:
        cols = {r[0] for r in c.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='analyst' AND table_name='query_history'"))}
    assert "rows" not in cols and "result" not in cols and "generated_sql" in cols


def test_read_only_role_cannot_read_history():
    with pytest.raises(Exception, match="permission denied"):
        with readonly_engine().connect() as c:
            c.exec_driver_sql("SELECT * FROM analyst.query_history")
