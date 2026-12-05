"""pgvector-backed knowledge base (schema kb.documents). Plain SQL, no framework."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text

# Words that carry no signal for keyword search.
_STOP = {
    "the","a","an","of","in","on","for","to","and","or","by","with","is","are","was","were","be","how","what",
    "which","who","whom","show","me","give","list","all","each","per","from","that","this","these","those",
    "have","has","had","do","does","did","many","much","there","their","our","we","us","i","you","it","its",
    "at","as","than","then","into","over","last","top","number","total",
}


@dataclass
class Doc:
    id: int
    kind: str
    name: str
    content: str
    meta: dict[str, Any] = field(default_factory=dict)
    score: float = 0.0


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


def build_tsquery(question: str) -> str:
    """OR-query of meaningful tokens (plainto_tsquery would AND everything and match almost nothing)."""
    toks = [t for t in re.findall(r"[a-z0-9]+", question.lower()) if t not in _STOP and len(t) > 1]
    return " | ".join(dict.fromkeys(toks))


def clear(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE kb.documents RESTART IDENTITY"))


def delete_schema_docs(engine: Engine, names: list[str]) -> None:
    if not names:
        return
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM kb.documents WHERE kind = 'schema' AND name = ANY(:names)"), {"names": names})


def insert_docs(engine: Engine, docs: list[tuple[str, str, str, dict, list[float]]]) -> None:
    """docs: (kind, name, content, meta, embedding)"""
    with engine.begin() as conn:
        for kind, name, content, meta, emb in docs:
            conn.execute(
                text(
                    "INSERT INTO kb.documents (kind, name, content, meta, embedding) "
                    "VALUES (:k, :n, :c, CAST(:m AS jsonb), CAST(:e AS vector))"
                ),
                {"k": kind, "n": name, "c": content, "m": json.dumps(meta), "e": _vec(emb)},
            )


def count_docs(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM kb.documents")).scalar_one()


def _row_to_doc(r: Any, score: float) -> Doc:
    return Doc(id=r[0], kind=r[1], name=r[2], content=r[3], meta=r[4] or {}, score=float(score or 0))


def vector_search(engine: Engine, qvec: list[float], kind: str, k: int) -> list[Doc]:
    sql = text(
        "SELECT id, kind, name, content, meta, 1 - (embedding <=> CAST(:q AS vector)) AS score "
        "FROM kb.documents WHERE kind = :kind ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
    )
    with engine.connect() as conn:
        return [_row_to_doc(r, r[5]) for r in conn.execute(sql, {"q": _vec(qvec), "kind": kind, "k": k})]


def keyword_search(engine: Engine, question: str, kind: str, k: int) -> list[Doc]:
    tsq = build_tsquery(question)
    if not tsq:
        return []
    sql = text(
        "SELECT id, kind, name, content, meta, ts_rank_cd(tsv, to_tsquery('english', :tsq)) AS score "
        "FROM kb.documents WHERE kind = :kind AND tsv @@ to_tsquery('english', :tsq) "
        "ORDER BY score DESC LIMIT :k"
    )
    with engine.connect() as conn:
        return [_row_to_doc(r, r[5]) for r in conn.execute(sql, {"tsq": tsq, "kind": kind, "k": k})]
