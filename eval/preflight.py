"""Checks that must pass BEFORE spending API quota on an evaluation. Each check returns (level, message);
level is 'ok', 'warn' or 'error'. An 'error' means the numbers would be wrong or the run would fail."""
from __future__ import annotations

from sqlalchemy import text

from app.config import get_settings
from app.db.connection import admin_engine
from app.rag import ingest as kb_ingest
from app.rag import schema_sync
from app.llm.base import Message

PLACEHOLDER_KEYS = ("", "dummy", "your-key", "changeme")


def check_database() -> tuple[str, str]:
    try:
        with admin_engine().connect() as c:
            n = c.execute(text("SELECT count(*) FROM public.orders")).scalar_one()
        return "ok", f"database reachable ({n} orders)"
    except Exception as e:
        return "error", f"database not reachable: {e.__class__.__name__}. Start it with `docker compose up -d db`."


def check_api_settings(oracle: bool) -> list[tuple[str, str]]:
    s = get_settings()
    if oracle:
        return [("warn", "ORACLE mode: no real model is used; scores prove nothing about quality")]
    out = []
    key = (s.gemini_api_key or "").strip().lower()
    if not key or any(key.startswith(p) for p in PLACEHOLDER_KEYS if p):
        out.append(("error", "GEMINI_API_KEY is missing or still a placeholder (edit .env)"))
    else:
        out.append(("ok", f"Gemini key present; model = {s.gemini_model}"))
    if s.embedding_provider == "hash":
        out.append(("error", "EMBEDDING_PROVIDER=hash: retrieval is not semantic, so RAG numbers would be meaningless. "
                             "Set EMBEDDING_PROVIDER=gemini in .env, then re-run `python -m app.rag.ingest`."))
    else:
        out.append(("ok", f"embeddings = {s.embedding_provider}/{s.embedding_model}"))
    return out


def check_knowledge_base() -> list[tuple[str, str]]:
    """The knowledge base is a COPY of the schema + glossary.yaml + examples.yaml stored in Postgres.
    Editing the YAML files does nothing until `python -m app.rag.ingest` re-embeds them."""
    eng = admin_engine()
    try:
        with eng.connect() as c:
            rows = c.execute(text("SELECT kind, name, content FROM kb.documents WHERE kind IN ('glossary','example')")).fetchall()
    except Exception as e:
        return [("error", f"knowledge base unreadable ({e.__class__.__name__}): run `python -m app.rag.ingest`")]
    stored = {(k, n): c for k, n, c in rows}
    wanted = {(k, n): c for k, n, c, _ in kb_ingest.glossary_documents() + kb_ingest.example_documents()}
    out = []
    if stored != wanted:
        stale = len(set(stored.items()) ^ set(wanted.items()))
        out.append(("error", f"knowledge base is STALE vs knowledge/*.yaml ({stale} differing entries). "
                             "Run `python -m app.rag.ingest` (or pass --reingest)."))
    else:
        out.append(("ok", f"glossary + examples in the knowledge base match knowledge/*.yaml ({len(wanted)} docs)"))
    diff = schema_sync.check(eng)
    out.append(("ok", "schema documents match the live database") if diff.in_sync
               else ("error", "schema documents differ from the database: run `python -m app.rag.schema_sync`"))
    return out


def check_leakage_guard(ctx) -> tuple[str, str]:
    from eval.leakage import check_leakage
    try:
        problems = check_leakage(ctx)
    except Exception as e:
        return "error", f"few-shot examples are invalid: {e}"
    if problems:
        return "error", "benchmark leakage: " + "; ".join(problems[:3])
    return "ok", "few-shot examples do not leak the benchmark"


def smoke_test(ctx) -> list[tuple[str, str]]:
    """One tiny LLM call and one embedding call, so a wrong key / model name / exhausted quota fails in seconds
    instead of 20 minutes into a run."""
    out = []
    try:
        r = ctx.llm.chat("Reply with the single word OK.", [Message(role="user", text="ping")])
        out.append(("ok", f"LLM call succeeded ({(r.text or '').strip()[:20]!r})"))
    except Exception as e:
        out.append(("error", f"LLM call failed: {str(e)[:200]}"))
    if ctx.retriever is not None:
        try:
            ctx.retriever.embedder.embed_query("smoke test")
            out.append(("ok", "embedding call succeeded"))
        except Exception as e:
            out.append(("error", f"embedding call failed: {str(e)[:200]}"))
    return out


def run_preflight(ctx, oracle: bool, smoke: bool = True) -> list[tuple[str, str]]:
    results = [check_database()]
    results += check_api_settings(oracle)
    if not oracle:
        results += check_knowledge_base()
    results.append(check_leakage_guard(ctx))
    if smoke and not oracle:
        results += smoke_test(ctx)
    return results


def print_preflight(results: list[tuple[str, str]]) -> bool:
    icon = {"ok": "[ ok ]", "warn": "[warn]", "error": "[FAIL]"}
    for level, msg in results:
        print(f"{icon[level]} {msg}")
    return not any(level == "error" for level, _ in results)
