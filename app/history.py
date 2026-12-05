"""Conversation + query history in PostgreSQL (schema `analyst`, see db/init/04_history.sql).

No authentication in this demo, so history is not scoped to a user: the browser holds a random conversation id.
In production you would add a user_id column and filter by the authenticated user.
Result rows are never stored.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from app.db.connection import admin_engine

log = logging.getLogger(__name__)
_DDL = Path(__file__).resolve().parents[1] / "db" / "init" / "04_history.sql"
_ready = False

_COLUMNS = (
    "id, conversation_id::text AS conversation_id, turn, created_at, question, standalone_question, mode, status, "
    "generated_sql, row_count, answer, error, attempts, input_tokens, output_tokens, latency_ms, retrieved_tables"
)


def ensure_schema(engine: Engine | None = None) -> None:
    """Create the history tables if they are missing (idempotent)."""
    global _ready
    if _ready:
        return
    engine = engine or admin_engine()
    with engine.begin() as conn:
        conn.exec_driver_sql(_DDL.read_text())
    _ready = True


def _row(r: Any) -> dict:
    d = dict(r._mapping)
    d["created_at"] = d["created_at"].isoformat() if d.get("created_at") else None
    d["retrieved_tables"] = list(d["retrieved_tables"] or [])
    return d


def ensure_conversation(conversation_id: str, engine: Engine | None = None) -> None:
    ensure_schema(engine)
    with (engine or admin_engine()).begin() as conn:
        conn.execute(text("INSERT INTO analyst.conversations (conversation_id) VALUES (CAST(:c AS uuid)) ON CONFLICT DO NOTHING"),
                     {"c": conversation_id})


def log_query(conversation_id: str, question: str, standalone_question: str | None, mode: str, out, engine: Engine | None = None) -> int:
    """Insert one turn and return its turn number. `out` is an app.agent.runner.RunOutput."""
    engine = engine or admin_engine()
    ensure_conversation(conversation_id, engine)
    sql = text(
        """
        INSERT INTO analyst.query_history
          (conversation_id, turn, question, standalone_question, mode, status, generated_sql, row_count, answer, error,
           attempts, input_tokens, output_tokens, latency_ms, retrieved_tables)
        SELECT CAST(:c AS uuid), COALESCE(MAX(turn), 0) + 1, :q, :sq, :mode, :status, :sql, :rc, :ans, :err,
               :att, :tin, :tout, :lat, CAST(:rt AS text[])
        FROM analyst.query_history WHERE conversation_id = CAST(:c AS uuid)
        RETURNING turn
        """
    )
    params = {
        "c": conversation_id, "q": question, "sq": standalone_question, "mode": mode, "status": out.status,
        "sql": out.sql, "rc": out.row_count, "ans": out.answer or None, "err": out.error, "att": out.attempts,
        "tin": out.input_tokens, "tout": out.output_tokens, "lat": out.latency_ms, "rt": list(out.retrieved_tables),
    }
    for attempt in (1, 2):  # two requests in the same conversation at once can collide on (conversation_id, turn)
        try:
            with engine.begin() as conn:
                return conn.execute(sql, params).scalar_one()
        except IntegrityError:
            if attempt == 2:
                raise
    raise RuntimeError("unreachable")


def recent_turns(conversation_id: str, limit: int = 4, engine: Engine | None = None) -> list[dict]:
    """Last `limit` turns of a conversation, OLDEST first (the order the rewriter reads them in)."""
    ensure_schema(engine)
    with (engine or admin_engine()).connect() as conn:
        rows = conn.execute(
            text(f"SELECT {_COLUMNS} FROM analyst.query_history WHERE conversation_id = CAST(:c AS uuid) ORDER BY turn DESC LIMIT :n"),
            {"c": conversation_id, "n": limit},
        ).all()
    return [_row(r) for r in reversed(rows)]


def list_conversation(conversation_id: str, limit: int = 50, engine: Engine | None = None) -> list[dict]:
    ensure_schema(engine)
    with (engine or admin_engine()).connect() as conn:
        rows = conn.execute(
            text(f"SELECT {_COLUMNS} FROM analyst.query_history WHERE conversation_id = CAST(:c AS uuid) ORDER BY turn DESC LIMIT :n"),
            {"c": conversation_id, "n": limit},
        ).all()
    return [_row(r) for r in rows]


def list_recent(limit: int = 50, engine: Engine | None = None) -> list[dict]:
    ensure_schema(engine)
    with (engine or admin_engine()).connect() as conn:
        rows = conn.execute(text(f"SELECT {_COLUMNS} FROM analyst.query_history ORDER BY created_at DESC, id DESC LIMIT :n"), {"n": limit}).all()
    return [_row(r) for r in rows]


def delete_conversation(conversation_id: str, engine: Engine | None = None) -> bool:
    ensure_schema(engine)
    with (engine or admin_engine()).begin() as conn:
        res = conn.execute(text("DELETE FROM analyst.conversations WHERE conversation_id = CAST(:c AS uuid)"), {"c": conversation_id})
    return res.rowcount > 0
