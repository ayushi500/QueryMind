"""Leakage guard: the few-shot pool (knowledge/examples.yaml) must not contain the benchmark's answers.

Two independent checks:
  1. wording:  an example question that is nearly identical to a benchmark question (similarity >= 0.85)
  2. behaviour: an example whose SQL returns exactly the same multi-row result as a benchmark question's gold SQL
Run it before every evaluation (eval.run_all does) and in the test suite.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

import yaml

from eval.scoring import load_questions, results_match

EXAMPLES_FILE = Path(__file__).resolve().parents[1] / "knowledge" / "examples.yaml"
SIMILARITY_LIMIT = 0.85


def load_examples() -> list[dict]:
    data = yaml.safe_load(EXAMPLES_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("knowledge/examples.yaml must be a YAML list of {question, sql} entries")
    for i, e in enumerate(data):
        if not isinstance(e, dict) or set(e) != {"question", "sql"} or not str(e["sql"]).strip():
            raise ValueError(f"examples.yaml entry #{i + 1} must have exactly the keys 'question' and 'sql' "
                             f"(is the YAML indentation broken?): {str(e)[:120]}")
        if "- question:" in e["sql"]:
            raise ValueError(f"examples.yaml entry #{i + 1}: another entry is nested inside this one's SQL (bad indentation)")
    return data


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", s.lower())).strip()


def wording_overlaps(examples: list[dict], questions: list[dict], limit: float = SIMILARITY_LIMIT) -> list[tuple]:
    hits = []
    for q in questions:
        for e in examples:
            r = difflib.SequenceMatcher(None, _norm(q["question"]), _norm(e["question"])).ratio()
            if r >= limit:
                hits.append((round(r, 2), q["id"], q["question"], e["question"]))
    return sorted(hits, reverse=True)


def result_overlaps(examples: list[dict], questions: list[dict], ctx) -> list[tuple]:
    """Examples whose SQL result equals a benchmark gold result (only multi-row results: a single number such
    as a COUNT can coincide by chance)."""
    from app.sql.execution import run_query

    gold = {}
    for q in questions:
        r = run_query(q["gold_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
        if r.row_count >= 2:
            gold[q["id"]] = r
    hits = []
    for e in examples:
        r = run_query(e["sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
        if r.row_count < 2:
            continue
        for qid, g in gold.items():
            if results_match(g.columns, g.rows, r.columns, r.rows):
                hits.append((qid, e["question"]))
    return hits


def check_leakage(ctx=None) -> list[str]:
    """Return a list of human-readable problems (empty list = clean)."""
    problems: list[str] = []
    examples = load_examples()
    questions = load_questions("all")["questions"]
    for ratio, qid, q, e in wording_overlaps(examples, questions):
        problems.append(f"example {e!r} is {ratio:.0%} similar to benchmark question {qid} {q!r}")
    if ctx is not None:
        for qid, e in result_overlaps(examples, questions, ctx):
            problems.append(f"example {e!r} returns exactly the gold result of benchmark question {qid}")
    return problems
