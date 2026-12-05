from app.rag.embeddings import HashEmbedder
from app.rag.retriever import rrf
from app.rag.store import build_tsquery


def test_rrf_prefers_documents_both_rankers_like():
    fused = rrf([[1, 2, 3], [3, 1, 9]])
    ids = [i for i, _ in fused]
    assert ids[:2] == [1, 3]  # in both lists
    assert set(ids) == {1, 2, 3, 9}


def test_rrf_single_ranker_keeps_order():
    assert [i for i, _ in rrf([[5, 4, 3]])] == [5, 4, 3]


def test_tsquery_drops_stopwords_and_ors_terms():
    assert build_tsquery("Show me the top 5 products by revenue") == "products | revenue"
    assert build_tsquery("   ") == ""


def test_hash_embedder_is_deterministic_and_normalised():
    e = HashEmbedder(64)
    a, b = e.embed_query("total revenue"), e.embed_query("total revenue")
    assert a == b and abs(sum(x * x for x in a) - 1.0) < 1e-9
