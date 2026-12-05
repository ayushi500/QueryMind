"""Build the knowledge base: schema docs + business glossary + approved example queries.

Run:  python -m app.rag.ingest
"""
from __future__ import annotations

from pathlib import Path

import yaml

from app.config import get_settings
from app.db.connection import admin_engine
from app.db.schema_info import TableInfo, load_schema, render_table, schema_doc_meta
from app.rag import store
from app.rag.embeddings import Embedder, get_embedder

KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "knowledge"


def schema_documents(tables: dict[str, TableInfo]) -> list[tuple[str, str, str, dict]]:
    """One document per table. The text includes the table description, columns, keys and categorical values."""
    docs = []
    for t in tables.values():
        docs.append(("schema", t.name, render_table(t), schema_doc_meta(t)))
    return docs


def glossary_documents() -> list[tuple[str, str, str, dict]]:
    entries = yaml.safe_load((KNOWLEDGE_DIR / "glossary.yaml").read_text())
    return [("glossary", e["term"], f"{e['term']}: {e['definition']}", {}) for e in entries]


def example_documents() -> list[tuple[str, str, str, dict]]:
    entries = yaml.safe_load((KNOWLEDGE_DIR / "examples.yaml").read_text())
    # Embed the QUESTION (that is what future questions will resemble); keep the SQL in content.
    return [("example", e["question"], f"Question: {e['question']}\nSQL: {e['sql'].strip()}", {}) for e in entries]


def ingest(embedder: Embedder | None = None) -> int:
    engine = admin_engine()
    embedder = embedder or get_embedder()
    tables = load_schema(engine)

    raw = schema_documents(tables) + glossary_documents() + example_documents()
    # what we embed: name + content (for examples the name is the question)
    vectors = embedder.embed_documents([f"{name}\n{content}" for _, name, content, _ in raw])

    store.clear(engine)
    store.insert_docs(engine, [(k, n, c, m, v) for (k, n, c, m), v in zip(raw, vectors)])
    return len(raw)


if __name__ == "__main__":
    n = ingest()
    print(f"Indexed {n} documents (provider={get_settings().embedding_provider}).")
