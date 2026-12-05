"""Wires the application together (schema, engines, LLM, retriever)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config import Settings, get_settings
from app.db.connection import admin_engine, readonly_engine
from app.db.schema_info import TableInfo, load_schema
from app.llm.base import LLMClient
from app.rag.embeddings import Embedder, get_embedder
from app.rag.retriever import Retriever


@dataclass
class AppContext:
    settings: Settings
    schema: dict[str, TableInfo]
    allowed_tables: set[str]
    llm: LLMClient
    retriever: Retriever | None
    readonly_engine: Any
    last_schema_sync: dict | None = None  # set by app/rag/schema_sync.py


def build_context(llm: LLMClient | None = None, embedder: Embedder | None = None) -> AppContext:
    s = get_settings()
    schema = load_schema(admin_engine())
    if llm is None:
        from app.llm.gemini import GeminiClient

        if not s.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
        llm = GeminiClient(s.gemini_api_key, s.gemini_model)
    retriever = None
    try:
        from app.rag.store import count_docs

        if count_docs(admin_engine()) > 0:
            retriever = Retriever(admin_engine(), embedder or get_embedder(s), schema, s)
    except Exception:  # knowledge base not built yet
        retriever = None
    return AppContext(s, schema, set(schema), llm, retriever, readonly_engine())
