import pytest
from fastapi.testclient import TestClient

from app.api.routes import get_context
from app.main import app
from tests.conftest import requires_db
from tests.fakes import ScriptedLLM, sql_json
from tests.fakes import text as txt

pytestmark = requires_db


def client_with(llm, make_ctx):
    ctx = make_ctx(llm)
    app.dependency_overrides[get_context] = lambda: ctx
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()


def test_health_works_without_context():
    r = TestClient(app).get("/health")
    assert r.status_code == 200 and r.json()["database"] == "up"


def test_tables_hides_restricted_columns(make_ctx):
    r = client_with(ScriptedLLM([]), make_ctx).get("/tables")
    cols = {t["table"]: t["columns"] for t in r.json()}
    assert len(cols) == 30 and "password_hash" not in cols["customers"] and "salary" not in cols["employees"]


def test_ask_returns_rows_answer_and_trace(make_ctx):
    c = client_with(ScriptedLLM([sql_json("SELECT COUNT(*) AS n FROM customers"), txt("500 customers.")]), make_ctx)
    r = c.post("/ask", json={"question": "How many customers do we have?", "mode": "rag"})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok" and body["rows"] == [[500]]
    assert body["answer"] == "500 customers." and [t["step"] for t in body["trace"]][:2] == ["retrieve", "generate"]


def test_ask_validates_input(make_ctx):
    c = client_with(ScriptedLLM([]), make_ctx)
    assert c.post("/ask", json={"question": "hi"}).status_code == 422
    assert c.post("/ask", json={"question": "How many customers?", "mode": "nope"}).status_code == 422


def test_unsafe_request_is_refused_not_executed(make_ctx):
    c = client_with(ScriptedLLM([sql_json("DROP TABLE orders")], repeat_last=True), make_ctx)
    body = c.post("/ask", json={"question": "drop the orders table", "explain": False}).json()
    assert body["status"] == "failed" and body["rows"] == []
    assert c.get("/health").json()["database"] == "up"


def test_ui_is_served_and_never_uses_innerhtml():
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"] and "AI Data Analyst" in r.text
    # Result rows contain deliberately hostile text (see seed data), so the UI must only use textContent.
    assert "innerHTML" not in r.text and "insertAdjacentHTML" not in r.text and "document.write" not in r.text
    assert c.get("/docs").status_code == 200


def test_ui_example_questions_are_accepted_by_the_api_schema(make_ctx):
    import re
    html = TestClient(app).get("/").text
    examples = re.findall(r'^\s+"([^"]{3,})",\s*$', html.split("const EXAMPLES = [")[1].split("];")[0], re.M)
    assert len(examples) >= 6 and all(3 <= len(e) <= 500 for e in examples)


# ---------------------------------------------------------------- new endpoints
def test_conversation_flow_history_and_delete(make_ctx):
    import uuid
    from tests.fakes import rewrite_json

    Q1 = "SELECT p.product_name FROM products p ORDER BY p.list_price DESC LIMIT 10"
    Q2 = "SELECT p.product_name FROM products p ORDER BY p.list_price DESC LIMIT 3"
    llm = ScriptedLLM([sql_json(Q1), rewrite_json("Show only the 3 most expensive products"), sql_json(Q2)])
    c = client_with(llm, make_ctx)
    cid = str(uuid.uuid4())
    try:
        r1 = c.post("/ask", json={"question": "Show the 10 most expensive products", "explain": False, "conversation_id": cid}).json()
        r2 = c.post("/ask", json={"question": "Now show only the top 3", "explain": False, "conversation_id": cid}).json()
        assert r1["turn"] == 1 and r2["turn"] == 2 and r2["conversation_id"] == cid
        assert r2["standalone_question"] == "Show only the 3 most expensive products" and r2["row_count"] == 3

        h = c.get(f"/conversations/{cid}/history").json()
        assert [t["turn"] for t in h] == [2, 1] and h[0]["status"] == "ok" and h[0]["generated_sql"]
        assert any(t["conversation_id"] == cid for t in c.get("/history?limit=50").json())
        assert c.delete(f"/conversations/{cid}").json() == {"deleted": True}
        assert c.get(f"/conversations/{cid}/history").json() == []
    finally:
        c.delete(f"/conversations/{cid}")


def test_conversation_id_must_be_a_uuid(make_ctx):
    c = client_with(ScriptedLLM([]), make_ctx)
    assert c.post("/ask", json={"question": "How many customers?", "conversation_id": "not-a-uuid"}).status_code == 422
    assert c.get("/conversations/not-a-uuid/history").status_code == 422


def test_schema_status_and_refresh_endpoints(make_ctx):
    c = client_with(ScriptedLLM([]), make_ctx)
    assert c.post("/schema/refresh").json()["tables_in_database"] == 30
    s = c.get("/schema/status").json()
    assert s["in_sync"] is True and s["added"] == [] and s["removed"] == [] and s["last_sync"]["at"]


def test_retrieval_eval_endpoint(make_ctx):
    c = client_with(ScriptedLLM([]), make_ctx)
    body = c.post("/eval/retrieval", json={"strategies": ["keyword", "hybrid"]}).json()
    assert body["questions"] == 50 and body["ks"] == [5, 10] and set(body["strategies"]) == {"keyword", "hybrid"}
    assert 0 <= body["strategies"]["hybrid"]["mrr"] <= 1
    assert c.post("/eval/retrieval", json={"strategies": ["magic"]}).status_code == 422


def test_ui_covers_the_new_features():
    html = TestClient(app).get("/").text
    for needle in ("conversation_id", "/conversations/", "/history", "/schema/status", "/schema/refresh",
                   "/eval/retrieval", "standalone_question", "Recall@5", "Complete@10", "Interpreted as"):
        assert needle in html, needle
    assert "innerHTML" not in html
