import pytest

from app.db.connection import admin_engine
from app.db.schema_info import load_schema
from app.rag.embeddings import HashEmbedder
from app.rag.evaluation import complete_at_k, evaluate_retrieval, recall_at_k, reciprocal_rank
from app.rag.retriever import STRATEGIES, Retriever
from tests.conftest import requires_db


def test_recall_at_k():
    ranked = ["a", "b", "c", "d"]
    assert recall_at_k(ranked, {"a", "c"}, 1) == 0.5
    assert recall_at_k(ranked, {"a", "c"}, 3) == 1.0
    assert recall_at_k(ranked, {"z"}, 4) == 0.0
    assert recall_at_k(ranked, {"a", "d", "z"}, 5) == pytest.approx(2 / 3)


def test_reciprocal_rank_uses_first_relevant_hit():
    assert reciprocal_rank(["x", "a", "c"], {"a", "c"}) == 0.5
    assert reciprocal_rank(["a"], {"a"}) == 1.0
    assert reciprocal_rank(["x", "y"], {"a"}) == 0.0


def test_complete_at_k_requires_every_relevant_table():
    assert complete_at_k(["a", "b", "c"], {"a", "c"}, 3) is True
    assert complete_at_k(["a", "b", "c"], {"a", "c"}, 2) is False


@requires_db
def test_evaluate_retrieval_shapes_and_invariants(kb_ready):
    r = Retriever(admin_engine(), HashEmbedder(), load_schema(admin_engine()))
    items = [
        {"id": "t1", "question": "which warehouse holds the most stock", "relevant": {"warehouses", "inventory"}},
        {"id": "t2", "question": "average support ticket resolution time", "relevant": {"support_tickets"}},
        {"id": "t3", "question": "revenue by product category", "relevant": {"order_items", "orders", "products", "categories"}},
    ]
    res = evaluate_retrieval(r, items, STRATEGIES)
    assert set(res["strategies"]) == set(STRATEGIES) and res["questions"] == 3
    for name, block in res["strategies"].items():
        s = block["summary"]
        assert all(0.0 <= s[k] <= 1.0 for k in ("recall@5", "recall@10", "mrr", "complete@5", "complete@10")), name
        assert s["recall@10"] >= s["recall@5"] and s["complete@10"] >= s["complete@5"], name
        assert all(len(q["ranked"]) <= 10 for q in block["per_question"])
    # keyword search finds the exact words in the support-ticket question
    kw = {q["id"]: q for q in res["strategies"]["keyword"]["per_question"]}
    assert kw["t2"]["ranked"][0] == "support_tickets" and kw["t2"]["mrr"] == 1.0


@requires_db
def test_unknown_strategy_is_rejected(kb_ready):
    r = Retriever(admin_engine(), HashEmbedder(), load_schema(admin_engine()))
    with pytest.raises(ValueError, match="unknown strategy"):
        r.rank_tables("x", "magic")
