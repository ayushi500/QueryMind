import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app import history
from app.api.schemas import AskRequest, AskResponse
from app.config import get_settings
from app.context import AppContext, build_context
from app.conversation import ask_in_conversation
from app.rag import schema_sync

log = logging.getLogger(__name__)

router = APIRouter()


def get_context(request: Request) -> AppContext:
    """Build the context lazily so /health works even before the API key is configured."""
    ctx = getattr(request.app.state, "ctx", None)
    if ctx is None:
        try:
            ctx = request.app.state.ctx = build_context()
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        try:  # automatic schema refresh on startup: pick up migrations made while the app was down
            schema_sync.refresh_context(ctx)
        except Exception as e:
            log.warning("startup schema refresh failed: %s", e)
    return ctx


@router.get("/health")
def health():
    from app.db.connection import admin_engine
    from app.rag.store import count_docs

    s = get_settings()
    info = {"status": "ok", "llm_configured": bool(s.gemini_api_key), "embedding_provider": s.embedding_provider}
    try:
        info["knowledge_base_documents"] = count_docs(admin_engine())
        info["database"] = "up"
    except Exception as e:
        info.update(status="degraded", database=f"down: {type(e).__name__}")
    return info


@router.get("/tables")
def tables(ctx: AppContext = Depends(get_context)):
    return [{"table": t.name, "description": t.comment, "columns": [c.name for c in t.visible_columns()]} for t in sorted(ctx.schema.values(), key=lambda t: t.name)]


@router.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, ctx: AppContext = Depends(get_context)):
    if req.mode in ("rag", "agent_rag") and ctx.retriever is None:
        raise HTTPException(
            status_code=409,
            detail="Knowledge base is empty. Run `python -m app.rag.ingest` first, or use mode=baseline/schema_retry/agent.",
        )
    return ask_in_conversation(ctx, req.question, req.mode, req.explain, str(req.conversation_id) if req.conversation_id else None)


# ---------------------------------------------------------------- query history
@router.get("/history")
def recent_history(limit: int = Query(30, ge=1, le=200)):
    """Most recent queries across all conversations (demo app: no authentication, so not scoped per user)."""
    return history.list_recent(limit)


@router.get("/conversations/{conversation_id}/history")
def conversation_history(conversation_id: UUID, limit: int = Query(50, ge=1, le=200)):
    return history.list_conversation(str(conversation_id), limit)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: UUID):
    return {"deleted": history.delete_conversation(str(conversation_id))}


# ---------------------------------------------------------------- schema refresh
@router.get("/schema/status")
def schema_status(ctx: AppContext = Depends(get_context)):
    """Compare the live database with the knowledge base WITHOUT changing anything."""
    diff = schema_sync.check()
    return {**diff.to_dict(), "tables_in_database": len(ctx.schema), "last_sync": ctx.last_schema_sync}


@router.post("/schema/refresh")
def schema_refresh(ctx: AppContext = Depends(get_context)):
    diff = schema_sync.refresh_context(ctx)
    return {**diff.to_dict(), "tables_in_database": len(ctx.schema), "last_sync": ctx.last_schema_sync}


# ---------------------------------------------------------------- retrieval evaluation
class RetrievalEvalRequest(BaseModel):
    strategies: list[str] = ["vector", "keyword", "hybrid", "hybrid_fk"]


@router.post("/eval/retrieval")
def retrieval_eval(req: RetrievalEvalRequest, ctx: AppContext = Depends(get_context)):
    """Recall@5, Recall@10, MRR and Complete@k per retrieval strategy over the 50 benchmark questions."""
    from app.rag.evaluation import evaluate_retrieval
    from app.rag.retriever import STRATEGIES
    from eval.run_retrieval_eval import benchmark_items

    if ctx.retriever is None:
        raise HTTPException(status_code=409, detail="Knowledge base is empty. Run `python -m app.rag.ingest` first.")
    bad = [x for x in req.strategies if x not in STRATEGIES]
    if bad:
        raise HTTPException(status_code=422, detail=f"Unknown strategies {bad}; choose from {list(STRATEGIES)}")
    res = evaluate_retrieval(ctx.retriever, benchmark_items(), req.strategies)
    return {
        "embedding_provider": ctx.settings.embedding_provider,
        "questions": res["questions"],
        "ks": res["ks"],
        "strategies": {name: r["summary"] for name, r in res["strategies"].items()},
    }
