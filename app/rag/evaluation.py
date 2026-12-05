"""Retrieval quality metrics for the table-retrieval step, independent of the LLM.

For each benchmark question the relevant tables are the tables its gold SQL uses. We rank tables with a retrieval
strategy and measure:
  Recall@k     fraction of the relevant tables found in the top k (averaged over questions)
  MRR          mean reciprocal rank of the FIRST relevant table (1/rank, 0 if none retrieved)
  Complete@k   fraction of questions where ALL relevant tables are in the top k. This is the one that matters most
               for SQL generation: a query with one missing table in context usually fails.
"""
from __future__ import annotations

from typing import Iterable

from app.rag.retriever import STRATEGIES, Retriever


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    return len(set(ranked[:k]) & relevant) / len(relevant)


def complete_at_k(ranked: list[str], relevant: set[str], k: int) -> bool:
    return relevant <= set(ranked[:k])


def reciprocal_rank(ranked: list[str], relevant: set[str]) -> float:
    for i, t in enumerate(ranked, start=1):
        if t in relevant:
            return 1.0 / i
    return 0.0


def evaluate_retrieval(
    retriever: Retriever,
    items: list[dict],  # each: {"id", "question", "relevant": set[str]}
    strategies: Iterable[str] = STRATEGIES,
    ks: tuple[int, ...] = (5, 10),
) -> dict:
    kmax = max(ks)
    # embed each question once, reuse the vector for every strategy
    qvecs = {it["id"]: retriever.embedder.embed_query(it["question"]) for it in items}
    results: dict[str, dict] = {}
    for strat in strategies:
        per_q = []
        for it in items:
            ranked = retriever.rank_tables(it["question"], strat, kmax, qvec=qvecs[it["id"]])
            rel = set(it["relevant"])
            row = {"id": it["id"], "question": it["question"], "relevant": sorted(rel), "ranked": ranked,
                   "mrr": reciprocal_rank(ranked, rel)}
            for k in ks:
                row[f"recall@{k}"] = recall_at_k(ranked, rel, k)
                row[f"complete@{k}"] = complete_at_k(ranked, rel, k)
            row["missing@kmax"] = sorted(rel - set(ranked[:kmax]))
            per_q.append(row)
        n = len(per_q)
        summary = {"mrr": round(sum(r["mrr"] for r in per_q) / n, 3)}
        for k in ks:
            summary[f"recall@{k}"] = round(sum(r[f"recall@{k}"] for r in per_q) / n, 3)
            summary[f"complete@{k}"] = round(sum(r[f"complete@{k}"] for r in per_q) / n, 3)
        summary["misses"] = [
            {"id": r["id"], "question": r["question"], "missing": r["missing@kmax"]} for r in per_q if r["missing@kmax"]
        ][:8]
        results[strat] = {"summary": summary, "per_question": per_q}
    return {"questions": len(items), "ks": list(ks), "strategies": results}
