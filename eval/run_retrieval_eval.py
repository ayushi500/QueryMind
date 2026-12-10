"""Measure retrieval quality (Recall@5, Recall@10, MRR, Complete@k) for each retrieval strategy.

    python -m eval.run_retrieval_eval [--split dev|heldout|all]

Needs only embeddings (a Gemini key, or EMBEDDING_PROVIDER=hash for a plumbing check; hash numbers are NOT meaningful).
The relevant tables of each question are the tables of its gold SQL (extracted with sqlglot).
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

from app.config import get_settings
from app.db.connection import admin_engine
from app.db.schema_info import load_schema
from app.rag.embeddings import get_embedder
from app.rag.evaluation import evaluate_retrieval
from app.rag.retriever import STRATEGIES, Retriever
from eval.run_eval import RESULTS_DIR
from eval.scoring import gold_tables, load_questions, questions_fingerprint


def benchmark_items(split: str = "dev") -> list[dict]:
    return [{"id": q["id"], "question": q["question"], "relevant": gold_tables(q["gold_sql"])}
            for q in load_questions(split)["questions"]]


def markdown(res: dict) -> str:
    ks = res["ks"]
    head = "| Strategy | " + " | ".join(f"Recall@{k}" for k in ks) + " | MRR | " + " | ".join(f"Complete@{k}" for k in ks) + " |"
    lines = [head, "|" + "---|" * (len(ks) * 2 + 2)]
    for name, r in res["strategies"].items():
        s = r["summary"]
        lines.append(f"| {name} | " + " | ".join(f"{s[f'recall@{k}']:.3f}" for k in ks) + f" | {s['mrr']:.3f} | "
                     + " | ".join(f"{s[f'complete@{k}']:.3f}" for k in ks) + " |")
    return "\n".join(lines)


def run(split: str = "dev") -> dict:
    s = get_settings()
    retriever = Retriever(admin_engine(), get_embedder(s), load_schema(admin_engine()), s)
    res = evaluate_retrieval(retriever, benchmark_items(split), STRATEGIES)
    print(f"Embedding provider: {s.embedding_provider}; split: {split}; {res['questions']} questions\n")
    if s.embedding_provider == "hash":
        print("WARNING: hash embeddings are not semantic; these numbers are only a plumbing check.\n")
    print(markdown(res))
    print("\nPer strategy, 'misses' lists questions whose needed tables were not all retrieved (see the JSON).")
    out = RESULTS_DIR / f"retrieval-{split}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"embedding_provider": s.embedding_provider, "embedding_model": s.embedding_model,
                               "split": split, "questions_hash": questions_fingerprint(split), **res}, indent=2))
    print(f"\nRaw results: {out}")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "heldout", "all"], default="dev")
    run(ap.parse_args().split)


if __name__ == "__main__":
    main()
