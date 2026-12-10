"""Error analysis: show gold vs predicted SQL and results for the questions a run got wrong.

    python -m eval.diagnose_results eval/results/<run>/rag.json            # every wrong question
    python -m eval.diagnose_results eval/results/<run>/rag.json m06 h03    # only these ids
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.context import build_context
from app.sql.execution import run_query


def show(label: str, sql: str | None, ctx) -> None:
    print(f"  {label}:\n    " + (sql or "(none)").strip().replace("\n", "\n    "))
    if not sql:
        return
    try:
        r = run_query(sql, ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
        print(f"    -> {r.row_count} row(s), columns {r.columns}; first rows: {r.rows[:4]}")
    except Exception as e:
        print(f"    -> {type(e).__name__}: {str(e)[:200]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("results_json", type=Path)
    ap.add_argument("ids", nargs="*", help="question ids (default: all wrong ones)")
    args = ap.parse_args()

    data = json.loads(args.results_json.read_text())
    records = data if isinstance(data, list) else data.get("records", [])
    wanted = [r for r in records if (r["id"] in args.ids if args.ids else not r["correct"] and r["status"] != "error")]
    ctx = build_context(llm=_NoLLM())
    seen = set()
    for r in wanted:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        print(f"\n{'=' * 70}\n{r['id']} [{r['difficulty']}] {r['question']}\n  outcome: {r['status']} / {r.get('failure_type')}  error: {r.get('error')}")
        if r.get("retrieved_tables") or r.get("needed_tables"):
            missing = sorted(set(r.get("needed_tables", [])) - set(r.get("retrieved_tables", [])))
            print(f"  needed tables: {r.get('needed_tables')}  missing from retrieval: {missing or 'none'}")
        show("GOLD", r["gold_sql"], ctx)
        show("PREDICTED", r.get("predicted_sql"), ctx)
    print(f"\n{len(seen)} question(s) shown.")


class _NoLLM:
    def chat(self, *a, **k):
        raise RuntimeError("diagnostics never call the model")


if __name__ == "__main__":
    main()
