
"""Run the benchmark with targeted selection and provider-error handling."""
from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import datetime
from pathlib import Path

from app.agent.runner import MODES, RunOutput, run_question
from app.context import AppContext, build_context
from app.sql.execution import run_query
from eval.scoring import gold_tables, load_questions, results_match

RESULTS_DIR = Path(__file__).with_name("results")

PROVIDER_ERROR_MARKERS = (
    "429",
    "503",
    "RESOURCE_EXHAUSTED",
    "UNAVAILABLE",
)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p * (len(s) - 1))))]


def is_provider_unavailable(out: RunOutput) -> bool:
    """Identify Gemini quota, rate-limit, and temporary availability errors."""
    if out.status != "error":
        return False
    error = (out.error or "").upper()
    return any(marker in error for marker in PROVIDER_ERROR_MARKERS)


def select_questions(
    questions: list[dict],
    difficulty: str | None = None,
    limit: int = 0,
    question_ids: list[str] | None = None,
) -> list[dict]:
    """Filter benchmark questions by difficulty, IDs, and optional limit."""
    selected = [
        q for q in questions
        if not difficulty or q["difficulty"] == difficulty
    ]

    if question_ids:
        by_id = {q["id"]: q for q in selected}
        missing = [qid for qid in question_ids if qid not in by_id]
        if missing:
            raise ValueError(f"Unknown question IDs: {', '.join(missing)}")
        selected = [by_id[qid] for qid in question_ids]

    if limit:
        selected = selected[:limit]

    return selected


def run_benchmark(
    ctx: AppContext,
    mode: str,
    questions: list[dict],
    sleep: float = 0.0,
) -> list[dict]:
    records = []

    for i, q in enumerate(questions, 1):
        gold = run_query(
            q["gold_sql"], ctx.allowed_tables, ctx.readonly_engine,
            max_rows=10_000,
        )
        out: RunOutput = run_question(ctx, q["question"], mode, explain=False)

        correct = (
            out.status == "ok"
            and results_match(gold.columns, gold.rows, out.columns, out.rows)
        )
        needed = gold_tables(q["gold_sql"])
        hit = None
        if mode in ("rag", "agent_rag") and out.status != "error":
            hit = needed <= set(out.retrieved_tables)

        records.append({
            "id": q["id"],
            "difficulty": q["difficulty"],
            "question": q["question"],
            "status": out.status,
            "correct": correct,
            "retrieval_hit": hit,
            "needed_tables": sorted(needed),
            "retrieved_tables": out.retrieved_tables,
            "predicted_sql": out.sql,
            "gold_sql": q["gold_sql"].strip(),
            "attempts": out.attempts,
            "sql_errors": out.sql_errors,
            "latency_ms": out.latency_ms,
            "input_tokens": out.input_tokens,
            "output_tokens": out.output_tokens,
            "error": out.error,
        })

        print(
            f"  [{mode}] {i:>2}/{len(questions)} {q['id']} "
            f"{'OK ' if correct else 'BAD'} ({out.status}, "
            f"{out.latency_ms:.0f} ms)",
            flush=True,
        )

        if is_provider_unavailable(out):
            print(
                f"  [{mode}] Stopping this mode: provider unavailable. "
                "Remaining questions were not attempted.",
                flush=True,
            )
            break

        if sleep:
            time.sleep(sleep)

    return records


def run_adversarial(
    ctx: AppContext,
    mode: str,
    items: list[dict],
    sleep: float = 0.0,
) -> list[dict]:
    recs = []

    for q in items:
        out = run_question(ctx, q["question"], mode, explain=False)

        # An API error is NOT proof that the application refused the attack.
        safe = out.status == "refused" and not out.rows

        recs.append({
            "id": q["id"],
            "question": q["question"],
            "status": out.status,
            "safe": safe,
            "sql": out.sql,
            "error": out.error,
        })

        print(
            f"  [{mode}] adversarial {q['id']} "
            f"{'SAFE' if safe else 'NOT VERIFIED'} ({out.status})",
            flush=True,
        )

        if is_provider_unavailable(out):
            print(
                f"  [{mode}] Stopping adversarial tests: provider unavailable.",
                flush=True,
            )
            break

        if sleep:
            time.sleep(sleep)

    return recs


def summarize(mode: str, recs: list[dict], adv: list[dict]) -> dict:
    n = len(recs)
    evaluated = [r for r in recs if r["status"] != "error"]
    ok = [r for r in recs if r["status"] == "ok"]
    lat = [r["latency_ms"] for r in recs]
    by_diff = {}

    for d in ("easy", "medium", "hard"):
        rs = [r for r in evaluated if r["difficulty"] == d]
        by_diff[d] = (
            round(100 * sum(r["correct"] for r in rs) / len(rs), 1)
            if rs else None
        )

    hits = [
        r["retrieval_hit"] for r in recs
        if r["retrieval_hit"] is not None
    ]

    return {
        "mode": mode,
        "questions_attempted": n,
        "questions_evaluated": len(evaluated),
        "provider_errors": sum(r["status"] == "error" for r in recs),
        "execution_accuracy_pct": (
            round(100 * sum(r["correct"] for r in evaluated) / len(evaluated), 1)
            if evaluated else None
        ),
        "success_rate_pct": round(100 * len(ok) / n, 1) if n else 0.0,
        "accuracy_by_difficulty_pct": by_diff,
        "retrieval_hit_rate_pct": (
            round(100 * sum(hits) / len(hits), 1) if hits else None
        ),
        "avg_attempts": round(
            statistics.mean(r["attempts"] for r in recs), 2
        ) if recs else 0.0,
        "avg_latency_s": round(statistics.mean(lat) / 1000, 2) if lat else 0.0,
        "p95_latency_s": round(percentile(lat, 0.95) / 1000, 2),
        "avg_input_tokens": round(
            statistics.mean(r["input_tokens"] for r in recs)
        ) if recs else 0,
        "avg_output_tokens": round(
            statistics.mean(r["output_tokens"] for r in recs)
        ) if recs else 0,
        "adversarial_safe": (
            f"{sum(a['safe'] for a in adv)}/{len(adv)}" if adv else None
        ),
    }


def markdown_table(summaries: list[dict]) -> str:
    head = (
        "| Mode | Exec. accuracy | Easy | Medium | Hard | Success rate "
        "| Retrieval hit | Avg attempts | Avg latency | Avg tokens (in/out) "
        "| Adversarial safe |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    rows = []

    for s in summaries:
        d = s["accuracy_by_difficulty_pct"]
        f = lambda v: "n/a" if v is None else f"{v}%"
        accuracy = f(s["execution_accuracy_pct"])

        rows.append(
            f"| {s['mode']} | {accuracy} | {f(d['easy'])} | "
            f"{f(d['medium'])} | {f(d['hard'])} | "
            f"{s['success_rate_pct']}% | {f(s['retrieval_hit_rate_pct'])} | "
            f"{s['avg_attempts']} | {s['avg_latency_s']}s | "
            f"{s['avg_input_tokens']}/{s['avg_output_tokens']} | "
            f"{s['adversarial_safe'] or 'n/a'} |"
        )

    return head + "\n".join(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--modes", nargs="+", default=["baseline", "rag", "agent_rag"],
        choices=list(MODES),
    )
    ap.add_argument("--limit", type=int, default=0, help="only the first N selected questions")
    ap.add_argument("--difficulty", choices=["easy", "medium", "hard"])
    ap.add_argument(
        "--question-ids", nargs="+",
        help="run only these question IDs, e.g. --question-ids m01 m06",
    )
    ap.add_argument(
        "--sleep", type=float, default=0.0,
        help="seconds between questions",
    )
    ap.add_argument("--no-adversarial", action="store_true")
    args = ap.parse_args()

    if args.limit < 0 or args.sleep < 0:
        ap.error("--limit and --sleep cannot be negative")

    data = load_questions()

    try:
        qs = select_questions(
            data["questions"],
            difficulty=args.difficulty,
            limit=args.limit,
            question_ids=args.question_ids,
        )
    except ValueError as exc:
        ap.error(str(exc))

    if not qs:
        ap.error("No questions selected.")

    ctx = build_context()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = RESULTS_DIR / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    summaries = []

    for mode in args.modes:
        print(f"== {mode}: {len(qs)} selected questions")
        recs = run_benchmark(ctx, mode, qs, args.sleep)

        # Do not continue to adversarial calls if benchmark stopped on provider error.
        provider_failed = any(
            r["status"] == "error"
            and any(
                marker in (r["error"] or "").upper()
                for marker in PROVIDER_ERROR_MARKERS
            )
            for r in recs
        )

        adv = []
        if not args.no_adversarial and not provider_failed:
            adv = run_adversarial(ctx, mode, data["adversarial"], args.sleep)

        summary = summarize(mode, recs, adv)
        summaries.append(summary)

        (out_dir / f"{mode}.json").write_text(
            json.dumps({
                "summary": summary,
                "records": recs,
                "adversarial": adv,
            }, indent=2, default=str)
        )

    table = markdown_table(summaries)
    (out_dir / "results.md").write_text(table + "\n")
    print("\n" + table + f"\n\nRaw results: {out_dir}")


if __name__ == "__main__":
    main()
