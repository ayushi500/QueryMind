"""Hybrid retrieval: vector search + keyword search, merged with Reciprocal Rank Fusion (RRF).

RRF is implemented here by hand (about ten lines) because it is the interesting part:
each ranker contributes 1 / (k + rank) for every document it returns, so a document that both
rankers like beats one that only a single ranker loves, and no score normalisation is needed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import Engine

from app.config import Settings, get_settings
from app.db.schema_info import TableInfo
from app.rag import store
from app.rag.embeddings import Embedder
from app.rag.store import Doc


STRATEGIES = ("vector", "keyword", "hybrid", "hybrid_fk")


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Merge several ranked id lists. Returns (id, fused_score) sorted best-first."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)


@dataclass
class RetrievedContext:
    tables: list[Doc] = field(default_factory=list)
    glossary: list[Doc] = field(default_factory=list)
    examples: list[Doc] = field(default_factory=list)
    bridged_tables: list[str] = field(default_factory=list)  # added via FK expansion

    @property
    def table_names(self) -> list[str]:
        return [d.name for d in self.tables]

    @property
    def all_table_names(self) -> list[str]:
        """Retrieved tables plus tables added by foreign-key expansion (order preserved, no duplicates)."""
        return list(dict.fromkeys(self.table_names + self.bridged_tables))

    def is_empty(self) -> bool:
        return not (self.tables or self.glossary or self.examples)


class Retriever:
    def __init__(self, engine: Engine, embedder: Embedder, schema: dict[str, TableInfo], settings: Settings | None = None):
        self.engine = engine
        self.embedder = embedder
        self.schema = schema
        self.s = settings or get_settings()

    def _hybrid(self, question: str, qvec: list[float], kind: str, top_k: int) -> list[Doc]:
        pool = top_k * 3
        vec = store.vector_search(self.engine, qvec, kind, pool)
        kw = store.keyword_search(self.engine, question, kind, pool)
        by_id = {d.id: d for d in vec + kw}
        fused = rrf([[d.id for d in vec], [d.id for d in kw]])
        out = []
        for doc_id, score in fused[:top_k]:
            d = by_id[doc_id]
            d.score = score
            out.append(d)
        return out

    def _bridge_tables(self, names: list[str], max_extra: int = 4) -> list[str]:
        """Foreign-key expansion, so the join path is complete even when a table has weak text similarity.

        1. Bridge tables: a table that links >= 2 retrieved tables (junction tables such as order_items).
        2. Parent tables: tables referenced by the best-ranked retrieved tables (e.g. order_items -> orders,
           which holds the `status` column needed for the revenue definition).
        """
        have = set(names)
        extra: list[str] = []
        for t in self.schema.values():
            if t.name in have:
                continue
            if len({fk.ref_table for fk in t.foreign_keys} & have) >= 2:
                extra.append(t.name)
        for name in names[:3]:  # best-ranked first
            for fk in self.schema[name].foreign_keys if name in self.schema else []:
                if fk.ref_table not in have and fk.ref_table not in extra:
                    extra.append(fk.ref_table)
        return extra[:max_extra]

    def rank_tables(self, question: str, strategy: str = "hybrid", k: int = 10, qvec: list[float] | None = None) -> list[str]:
        """Ranked table names for ONE strategy; used by the retrieval evaluation to compare strategies.

        vector | keyword | hybrid (RRF) | hybrid_fk (hybrid head + foreign-key expansion, as the pipeline does)
        """
        if strategy not in STRATEGIES:
            raise ValueError(f"unknown strategy {strategy!r}; choose from {STRATEGIES}")
        if qvec is None and strategy != "keyword":
            qvec = self.embedder.embed_query(question)
        if strategy == "vector":
            names = [d.name for d in store.vector_search(self.engine, qvec, "schema", k)]
        elif strategy == "keyword":
            names = [d.name for d in store.keyword_search(self.engine, question, "schema", k)]
        else:
            names = [d.name for d in self._hybrid(question, qvec, "schema", k)]
        if strategy == "hybrid_fk":
            head = names[: self.s.retrieval_top_tables]
            bridged = [b for b in self._bridge_tables(head) if b not in head]
            names = head + bridged + [n for n in names[len(head):] if n not in bridged]
        return names[:k]

    def retrieve(self, question: str) -> RetrievedContext:
        qvec = self.embedder.embed_query(question)
        ctx = RetrievedContext(
            tables=self._hybrid(question, qvec, "schema", self.s.retrieval_top_tables),
            glossary=self._hybrid(question, qvec, "glossary", self.s.retrieval_top_glossary),
            examples=self._hybrid(question, qvec, "example", self.s.retrieval_top_examples),
        )
        ctx.bridged_tables = self._bridge_tables(ctx.table_names)
        return ctx
