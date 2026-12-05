import os

os.environ.setdefault("EMBEDDING_PROVIDER", "hash")  # offline embeddings for tests

import pytest


def _db_ok() -> bool:
    try:
        from app.db.connection import admin_engine

        with admin_engine().connect():
            return True
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_ok(), reason="Postgres not reachable (docker compose up -d db)")


@pytest.fixture(scope="session")
def kb_ready():
    from app.db.connection import admin_engine
    from app.rag.ingest import ingest
    from app.rag.embeddings import HashEmbedder
    from app.rag.store import count_docs

    if count_docs(admin_engine()) == 0:
        ingest(HashEmbedder())
    return True


@pytest.fixture
def make_ctx(kb_ready):
    from app.context import build_context
    from app.rag.embeddings import HashEmbedder

    def _make(llm):
        return build_context(llm=llm, embedder=HashEmbedder())

    return _make
