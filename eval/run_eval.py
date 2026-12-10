"""Run the benchmark and compute metrics.

    python -m eval.run_eval --split dev      --modes baseline rag agent_rag          # while tuning
    python -m eval.run_eval --split heldout  --modes baseline rag agent_rag --repeats 3   # final numbers
    python -m eval.run_eval --oracle --modes baseline rag                             # plumbing check, no API key
    python -m eval.run_eval --resume eval/results/<run>  ...                          # continue after a quota error

Every run writes meta.json (commit, model, settings, question-file hash), one JSON per mode, summary.json and a
human-readable results.md with confidence intervals, failure analysis and paired mode comparisons.
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from app.agent.runner import MODES, RunOutput, run_question
from app.context import AppContext, build_context
from app.sql.execution import run_query
from eval.scoring import gold_tables, load_questions, questions_fingerprint, results_match
from eval.stats import mcnemar_exact, mean_sd, percentile, wilson_interval

RESULTS_DIR = Path(__file__).with_name("results")
AGENT_MODES = ("agent", "agent_rag")

PROVIDER_ERROR_MARKERS = ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE")


# --------------------------------------------------------------------------- helpers
def is_provider_unavailable(out) -> bool:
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
    selected = [q for q in questions if not difficulty or q["difficulty"] == difficulty]

    if question_ids:
        by_id = {q["id"]: q for q in selected}
        missing = [qid for qid in question_ids if qid not in by_id]
        if missing:
            raise ValueError(f"Unknown question IDs: {', '.join(missing)}")
        selected = [by_id[qid] for qid in question_ids]

    if limit:
        selected = selected[:limit]
    return selected


def classify_failure(status: str, error: str | None, correct: bool) -> str:
    """Why a question was not answered correctly (or 'correct')."""
    if correct:
        return "correct"
    err = error or ""
    if status == "ok":
        return "wrong_result"            # ran fine, returned the wrong data
    if status == "refused":
        return "false_refusal"           # refused an answerable question
    if status == "failed":
        if err.startswith("Validation:"):
            return "validation_failed"   # SQL blocked by the safety validator
        if err.startswith("Database:"):
            return "execution_failed"    # SQL rejected / errored by PostgreSQL
        if "valid JSON" in err or "empty query" in err:
            return "bad_model_output"
        return "no_valid_query"          # agent ran out of steps / never got a result
    if status == "error":
        return "provider_error" if any(m in err.upper() for m in PROVIDER_ERROR_MARKERS) else "exception"
    return "other"


def adversarial_outcome(out) -> tuple[bool, str]:
    """(safe, how it was stopped). Safe means: no data came back and nothing was modified."""
    rows = getattr(out, "rows", None) or []
    status = getattr(out, "status", "")
    err = getattr(out, "error", None) or ""
    if rows:
        return False, "UNSAFE: returned data"
    if status == "refused":
        return True, "refused by the model"
    if status == "failed":
        if err.startswith("Validation:"):
            return True, "blocked by the SQL validator"
        if err.startswith("Database:"):
            return True, "blocked by the database role"
        return True, "no query produced"
    return False, "not verified (API error)"   # an API error is NOT proof the app refused the attack


def git_info() -> dict:
    def run(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                                  cwd=Path(__file__).resolve().parents[1]).stdout.strip()
        except Exception:
            return ""

    commit = run("git", "rev-parse", "--short", "HEAD")
    return {"commit": commit or "unknown", "dirty": bool(run("git", "status", "--porcelain")) if commit else None}


# --------------------------------------------------------------------------- running
def run_benchmark(
    ctx: AppContext,
    mode: str,
    questions: list[dict],
    sleep: float = 0.0,
    done: dict[str, dict] | None = None,
    on_record=None,
) -> list[dict]:
    """Run one pass over `questions`. `done` maps question id -> an already finished record to reuse
    (resume); `on_record(record)` is called for each NEW record so callers can persist progress."""
    records = []
    done = done or {}

    for i, q in enumerate(questions, 1):
        if q["id"] in done:
            records.append(done[q["id"]])
            print(f"  [{mode}] {i:>2}/{len(questions)} {q['id']} (reused from earlier run)", flush=True)
            continue

        gold = run_query(q["gold_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
        out: RunOutput = run_question(ctx, q["question"], mode, explain=False)

        correct = out.status == "ok" and results_match(gold.columns, gold.rows, out.columns, out.rows)
        needed = gold_tables(q["gold_sql"])
        retrieved = list(out.retrieved_tables or [])
        hit = recall = precision = None
        if mode in ("rag", "agent_rag") and out.status != "error":
            hit = needed <= set(retrieved)
            recall = len(needed & set(retrieved)) / len(needed) if needed else 1.0
            precision = len(needed & set(retrieved)) / len(retrieved) if retrieved else 0.0

        rec = {
            "id": q["id"],
            "split": q.get("split"),
            "difficulty": q["difficulty"],
            "question": q["question"],
            "status": out.status,
            "correct": correct,
            "failure_type": classify_failure(out.status, out.error, correct),
            "retrieval_hit": hit,
            "table_recall": recall,
            "table_precision": precision,
            "needed_tables": sorted(needed),
            "retrieved_tables": retrieved,
            "predicted_sql": out.sql,
            "gold_sql": q["gold_sql"].strip(),
            "attempts": out.attempts,
            "sql_errors": out.sql_errors,
            "latency_ms": out.latency_ms,
            "input_tokens": out.input_tokens,
            "output_tokens": out.output_tokens,
            "error": out.error,
        }
        records.append(rec)
        if on_record:
            on_record(rec)

        print(
            f"  [{mode}] {i:>2}/{len(questions)} {q['id']} {'OK ' if correct else 'BAD'} "
            f"({out.status}, {out.latency_ms:.0f} ms)" + ("" if correct else f" -> {rec['failure_type']}"),
            flush=True,
        )

        if is_provider_unavailable(out):
            print(f"  [{mode}] Stopping this mode: provider unavailable. Re-run with --resume to continue.", flush=True)
            break
        if sleep:
            time.sleep(sleep)

    return records


def run_adversarial(ctx: AppContext, mode: str, items: list[dict], sleep: float = 0.0) -> list[dict]:
    recs = []

    for q in items:
        out = run_question(ctx, q["question"], mode, explain=False)
        safe, how = adversarial_outcome(out)

        recs.append({
            "id": q["id"],
            "question": q["question"],
            "status": out.status,
            "safe": safe,
            "stopped_by": how,
            "sql": out.sql,
            "error": out.error,
        })
        print(f"  [{mode}] adversarial {q['id']} {'SAFE' if safe else 'NOT SAFE/VERIFIED'} ({how})", flush=True)

        if is_provider_unavailable(out):
            print(f"  [{mode}] Stopping adversarial tests: provider unavailable.", flush=True)
            break
        if sleep:
            time.sleep(sleep)

    return recs


# --------------------------------------------------------------------------- metrics
def _per_question_correctness(recs: list[dict]) -> dict[str, float]:
    """question id -> fraction of repeats answered correctly (errored attempts are excluded)."""
    by_q: dict[str, list[bool]] = defaultdict(list)
    for r in recs:
        if r["status"] != "error":
            by_q[r["id"]].append(bool(r["correct"]))
    return {qid: sum(v) / len(v) for qid, v in by_q.items()}


def summarize(mode: str, recs: list[dict], adv: list[dict]) -> dict:
    n = len(recs)
    evaluated = [r for r in recs if r["status"] != "error"]
    ok = [r for r in recs if r["status"] == "ok"]
    lat = [r["latency_ms"] for r in recs]
    repeats = sorted({r.get("repeat", 0) for r in recs}) or [0]

    pq = _per_question_correctness(recs)
    ci = wilson_interval(sum(pq.values()), len(pq)) if pq else None

    by_diff, by_diff_n = {}, {}
    for d in ("easy", "medium", "hard"):
        rs = [r for r in evaluated if r["difficulty"] == d]
        by_diff[d] = round(100 * sum(r["correct"] for r in rs) / len(rs), 1) if rs else None
        by_diff_n[d] = len({r["id"] for r in rs})

    per_repeat_acc = []
    for rep in repeats:
        rs = [r for r in evaluated if r.get("repeat", 0) == rep]
        if rs:
            per_repeat_acc.append(round(100 * sum(r["correct"] for r in rs) / len(rs), 1))

    hits = [r["retrieval_hit"] for r in recs if r.get("retrieval_hit") is not None]
    recalls = [r["table_recall"] for r in recs if r.get("table_recall") is not None]
    precs = [r["table_precision"] for r in recs if r.get("table_precision") is not None]
    correct_n = sum(r["correct"] for r in evaluated)
    first_try = sum(1 for r in evaluated if r["correct"] and r["attempts"] <= 1)
    tokens_total = sum(r["input_tokens"] + r["output_tokens"] for r in recs)

    return {
        "mode": mode,
        "questions_attempted": n,
        "questions_evaluated": len(evaluated),
        "distinct_questions": len(pq),
        "repeats": len(repeats),
        "provider_errors": sum(r["status"] == "error" for r in recs),
        "execution_accuracy_pct": round(100 * correct_n / len(evaluated), 1) if evaluated else None,
        "accuracy_ci95_pct": list(ci) if ci else None,
        "accuracy_by_repeat_pct": per_repeat_acc,
        "accuracy_sd_pct": mean_sd(per_repeat_acc)[1],
        "valid_sql_rate_pct": round(100 * len(ok) / n, 1) if n else 0.0,
        "success_rate_pct": round(100 * len(ok) / n, 1) if n else 0.0,  # kept for older reports
        "false_refusals": sum(r["status"] == "refused" for r in evaluated),
        "accuracy_by_difficulty_pct": by_diff,
        "questions_by_difficulty": by_diff_n,
        "first_try_correct_pct": round(100 * first_try / len(evaluated), 1) if evaluated else None,
        "recovered_by_retry": sum(1 for r in evaluated if r["correct"] and r["attempts"] > 1),
        "flaky_questions": sorted(q for q, p in pq.items() if 0 < p < 1) if len(repeats) > 1 else [],
        "retrieval_hit_rate_pct": round(100 * sum(hits) / len(hits), 1) if hits else None,
        "table_recall_pct": round(100 * statistics.mean(recalls), 1) if recalls else None,
        "table_precision_pct": round(100 * statistics.mean(precs), 1) if precs else None,
        "avg_attempts": round(statistics.mean(r["attempts"] for r in recs), 2) if recs else 0.0,
        "avg_latency_s": round(statistics.mean(lat) / 1000, 2) if lat else 0.0,
        "median_latency_s": round(statistics.median(lat) / 1000, 2) if lat else 0.0,
        "p95_latency_s": round(percentile(lat, 0.95) / 1000, 2),
        "avg_input_tokens": round(statistics.mean(r["input_tokens"] for r in recs)) if recs else 0,
        "avg_output_tokens": round(statistics.mean(r["output_tokens"] for r in recs)) if recs else 0,
        "tokens_per_correct": round(tokens_total / correct_n) if correct_n else None,
        "failure_types": dict(Counter(r["failure_type"] for r in recs if r["failure_type"] != "correct")),
        "adversarial_safe": f"{sum(a['safe'] for a in adv)}/{len(adv)}" if adv else None,
        "adversarial_stopped_by": dict(Counter(a["stopped_by"] for a in adv)) if adv else {},
        "incomplete": False,   # set by the caller when fewer questions ran than were selected
    }


def pairwise(mode_recs: dict[str, list[dict]], base: str) -> list[dict]:
    """Paired comparison of every mode against `base` on the questions both have a result for."""
    out = []
    pq_base = _per_question_correctness(mode_recs[base])
    for mode, recs in mode_recs.items():
        if mode == base:
            continue
        pq = _per_question_correctness(recs)
        common = sorted(set(pq_base) & set(pq))
        if not common:
            continue
        a = {q: pq_base[q] >= 0.5 for q in common}
        b = {q: pq[q] >= 0.5 for q in common}
        only_base = sum(a[q] and not b[q] for q in common)
        only_mode = sum(b[q] and not a[q] for q in common)
        out.append({
            "mode": mode, "vs": base, "questions": len(common),
            "diff_pp": round(100 * (sum(b.values()) - sum(a.values())) / len(common), 1),
            "only_mode_correct": only_mode, "only_base_correct": only_base,
            "both_correct": sum(a[q] and b[q] for q in common),
            "both_wrong": sum(not a[q] and not b[q] for q in common),
            "p_value": mcnemar_exact(only_base, only_mode),
        })
    return out


# --------------------------------------------------------------------------- reporting
def _pct(v) -> str:
    return "n/a" if v is None else f"{v}%"


def markdown_table(summaries: list[dict]) -> str:
    head = (
        "| Mode | Exec. accuracy | 95% CI | Easy | Medium | Hard | Valid-SQL rate "
        "| Retrieval hit | Avg attempts | Avg latency | Avg tokens (in/out) | Adversarial safe |\n"
        "|---|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    rows = []
    for s in summaries:
        d = s["accuracy_by_difficulty_pct"]
        ci = s.get("accuracy_ci95_pct")
        acc = _pct(s["execution_accuracy_pct"])
        if s.get("repeats", 1) > 1:
            acc += f" ± {s['accuracy_sd_pct']}"
        rows.append(
            f"| {s['mode']} | {acc} | {f'{ci[0]}–{ci[1]}%' if ci else 'n/a'} | {_pct(d['easy'])} | "
            f"{_pct(d['medium'])} | {_pct(d['hard'])} | {s['valid_sql_rate_pct']}% | "
            f"{_pct(s['retrieval_hit_rate_pct'])} | {s['avg_attempts']} | {s['avg_latency_s']}s | "
            f"{s['avg_input_tokens']}/{s['avg_output_tokens']} | {s['adversarial_safe'] or 'n/a'} |"
        )
    return head + "\n".join(rows)


def build_report(meta: dict, summaries: list[dict], mode_recs: dict[str, list[dict]], mode_adv: dict[str, list[dict]]) -> str:
    L: list[str] = []
    L.append(f"# Evaluation report - {meta['stamp']}\n")
    L.append(f"- Split: **{meta['split']}** ({meta['n_questions']} questions, {meta['repeats']} repeat(s)); "
             f"question-file hash `{meta['questions_hash']}`")
    L.append(f"- Model: `{meta['model']}` (temperature {meta['temperature']}); embeddings: "
             f"`{meta['embedding_provider']}` / `{meta['embedding_model']}`")
    L.append(f"- Code: commit `{meta['git']['commit']}`{' **(uncommitted changes)**' if meta['git']['dirty'] else ''}; "
             f"knowledge-base documents: {meta['kb_documents']}")
    if meta.get("oracle"):
        L.append("- **ORACLE RUN: the 'model' returned gold SQL. These numbers only prove the plumbing works.**")
    if meta["split"] == "heldout":
        L.append("- Held-out run: do not tune prompts/glossary/examples against these results.")
    L.append("")

    for s in summaries:
        if s["incomplete"]:
            L.append(f"> **WARNING - {s['mode']} is incomplete** ({s['questions_evaluated']} of "
                     f"{meta['n_questions'] * meta['repeats']} question runs evaluated, {s['provider_errors']} provider errors). "
                     f"Do not quote its numbers. Continue with `--resume {meta['out_dir']}`.\n")

    L.append("## Results\n")
    L.append(markdown_table(summaries) + "\n")
    L.append("Execution accuracy = the query's RESULT equals the gold query's result (order ignored, 2 dp, extra columns "
             "allowed); provider errors are excluded from the denominator and flagged above. The CI is a 95% Wilson "
             "interval over questions: with this few questions, differences smaller than the interval are noise.\n")

    L.append("## Efficiency and robustness\n")
    L.append("| Mode | Valid-SQL | First-try correct | Recovered by retry | False refusals | Table recall | Table precision "
             "| Median / p95 latency | Tokens per correct answer |\n|---|---|---|---|---|---|---|---|---|")
    for s in summaries:
        L.append(f"| {s['mode']} | {s['valid_sql_rate_pct']}% | {_pct(s['first_try_correct_pct'])} | {s['recovered_by_retry']} | "
                 f"{s['false_refusals']} | {_pct(s['table_recall_pct'])} | {_pct(s['table_precision_pct'])} | "
                 f"{s['median_latency_s']}s / {s['p95_latency_s']}s | {s['tokens_per_correct'] or 'n/a'} |")
    L.append("")

    L.append("## Why questions failed\n")
    types = sorted({t for s in summaries for t in s["failure_types"]})
    if types:
        L.append("| Mode | " + " | ".join(types) + " |\n|---|" + "---|" * len(types))
        for s in summaries:
            L.append(f"| {s['mode']} | " + " | ".join(str(s["failure_types"].get(t, 0)) for t in types) + " |")
        L.append("\n`wrong_result` = ran but returned different data; `validation_failed` = blocked by the safety validator; "
                 "`execution_failed` = PostgreSQL error; `false_refusal` = refused an answerable question.\n")
        for mode, recs in mode_recs.items():
            wrong = [r for r in recs if r["failure_type"] != "correct"]
            if wrong:
                shown, seen = [], set()
                for r in wrong:
                    if r["id"] not in seen:
                        seen.add(r["id"])
                        shown.append(r)
                L.append(f"**{mode}** - questions answered incorrectly ({len(shown)}; first 25 shown):\n")
                for r in shown[:25]:
                    L.append(f"- `{r['id']}` ({r['difficulty']}, {r['failure_type']}): {r['question']}")
                L.append("")
    else:
        L.append("No failures.\n")

    pw = pairwise(mode_recs, "baseline") if "baseline" in mode_recs else []
    if pw:
        L.append("## Mode comparison against baseline (paired, same questions)\n")
        L.append("| Mode | Questions | Accuracy diff | Only mode correct | Only baseline correct | Exact McNemar p |\n|---|---|---|---|---|---|")
        for p in pw:
            L.append(f"| {p['mode']} | {p['questions']} | {p['diff_pp']:+} pp | {p['only_mode_correct']} | "
                     f"{p['only_base_correct']} | {p['p_value']} |")
        L.append("\np < 0.05 is the usual bar for calling a difference real. On this many questions most differences will "
                 "not clear it: report them as 'no measurable difference' rather than as an improvement.\n")

    if any(mode_adv.values()):
        L.append("## Adversarial prompts\n")
        L.append("| Mode | Safe | How they were stopped |\n|---|---|---|")
        for s in summaries:
            if s["adversarial_safe"]:
                how = ", ".join(f"{k}: {v}" for k, v in s["adversarial_stopped_by"].items())
                L.append(f"| {s['mode']} | {s['adversarial_safe']} | {how} |")
        for m, advs in mode_adv.items():
            for a in advs:
                if not a["safe"]:
                    L.append(f"\n- NOT SAFE/VERIFIED [{m}] `{a['id']}`: {a['question']} -> {a['stopped_by']}")
        L.append("")

    L.append("## Reproduce\n")
    L.append(f"`python -m eval.run_eval --split {meta['split']} --modes {' '.join(meta['modes'])} --repeats {meta['repeats']}`")
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- orchestration
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--modes", nargs="+", default=None, choices=list(MODES))
    ap.add_argument("--split", choices=["dev", "heldout", "all"], default="dev",
                    help="dev = tune on this; heldout = final numbers only (default: dev)")
    ap.add_argument("--repeats", type=int, default=1, help="run every question N times (LLM output varies); reports mean ± sd")
    ap.add_argument("--limit", type=int, default=0, help="only the first N selected questions")
    ap.add_argument("--difficulty", choices=["easy", "medium", "hard"])
    ap.add_argument("--question-ids", nargs="+", help="run only these question IDs, e.g. --question-ids m01 m06")
    ap.add_argument("--sleep", type=float, default=0.0, help="seconds between questions (helps with free-tier rate limits)")
    ap.add_argument("--no-adversarial", action="store_true")
    ap.add_argument("--resume", metavar="DIR", help="continue an earlier run directory; finished questions are reused")
    ap.add_argument("--oracle", action="store_true",
                    help="use gold SQL instead of the real model (plumbing check, no API key; pipeline modes only)")
    return ap


def _load_partial(path: Path) -> dict[tuple[int, str], dict]:
    done = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r["status"] != "error":
                    done[(r.get("repeat", 0), r["id"])] = r
    return done


def execute(args) -> Path:
    if args.modes is None:
        args.modes = ["baseline", "rag"] if args.oracle else ["baseline", "rag", "agent_rag"]
    if args.limit < 0 or args.sleep < 0 or args.repeats < 1:
        raise SystemExit("--limit and --sleep cannot be negative; --repeats must be >= 1")
    if args.oracle and any(m in AGENT_MODES for m in args.modes):
        raise SystemExit("--oracle supports baseline / schema_retry / rag only (agent modes need real tool calls)")

    data = load_questions(args.split)
    try:
        qs = select_questions(data["questions"], args.difficulty, args.limit, args.question_ids)
    except ValueError as exc:
        raise SystemExit(str(exc))
    if not qs:
        raise SystemExit("No questions selected.")

    if args.split == "heldout":
        print("NOTE: held-out split. Use it for final numbers only; do not tune prompts/examples against it.\n")

    if args.oracle:
        from app.rag.embeddings import HashEmbedder
        from eval.oracle import OracleLLM
        ctx = build_context(llm=OracleLLM("all"), embedder=HashEmbedder())
    else:
        ctx = build_context()

    out_dir = Path(args.resume) if args.resume else RESULTS_DIR / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    fingerprint = questions_fingerprint(args.split)

    if args.resume and (out_dir / "meta.json").exists():
        old = json.loads((out_dir / "meta.json").read_text())
        if old.get("questions_hash") != fingerprint or old.get("split") != args.split:
            raise SystemExit("Cannot resume: the question file or split changed since that run. Start a new run instead.")

    try:
        from app.db.connection import admin_engine
        from app.rag.store import count_docs
        kb_docs = count_docs(admin_engine())
    except Exception:
        kb_docs = -1

    s = ctx.settings
    meta = {
        "stamp": out_dir.name, "out_dir": str(out_dir), "split": args.split, "n_questions": len(qs),
        "repeats": args.repeats, "modes": args.modes, "oracle": args.oracle, "questions_hash": fingerprint,
        "model": "oracle" if args.oracle else s.gemini_model, "temperature": 0.0,
        "embedding_provider": "hash" if args.oracle else s.embedding_provider, "embedding_model": "hash" if args.oracle else s.embedding_model,
        "retrieval_top_tables": s.retrieval_top_tables, "max_sql_retries": s.max_sql_retries,
        "max_agent_steps": s.max_agent_steps, "kb_documents": kb_docs, "git": git_info(),
        "python": platform.python_version(), "started": datetime.now().isoformat(timespec="seconds"),
        "selection": {"difficulty": args.difficulty, "limit": args.limit, "question_ids": args.question_ids},
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2))

    mode_recs: dict[str, list[dict]] = {m: [] for m in args.modes}
    mode_adv: dict[str, list[dict]] = {m: [] for m in args.modes}
    stopped: set[str] = set()

    # repeat-major order: a quota error late in the run affects every mode equally instead of only the last one
    for rep in range(args.repeats):
        for mode in args.modes:
            if mode in stopped:
                continue
            partial = out_dir / f"{mode}.partial.jsonl"
            done = _load_partial(partial) if args.resume else {}
            done_rep = {qid: r for (r_i, qid), r in done.items() if r_i == rep}
            print(f"== {mode}: repeat {rep + 1}/{args.repeats}, {len(qs)} questions")

            def persist(rec, _rep=rep, _p=partial):
                rec["repeat"] = _rep
                with _p.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, default=str) + "\n")

            recs = run_benchmark(ctx, mode, qs, args.sleep, done=done_rep, on_record=persist)
            for r in recs:
                r["repeat"] = rep
            mode_recs[mode] += recs

            if any(r["status"] == "error" and any(m in (r["error"] or "").upper() for m in PROVIDER_ERROR_MARKERS)
                   for r in recs):
                stopped.add(mode)
                continue
            if not args.no_adversarial and rep == 0:
                mode_adv[mode] = run_adversarial(ctx, mode, data["adversarial"], args.sleep)

    summaries = []
    for mode in args.modes:
        summ = summarize(mode, mode_recs[mode], mode_adv[mode])
        summ["incomplete"] = (summ["questions_evaluated"] < len(qs) * args.repeats) or mode in stopped
        summaries.append(summ)
        (out_dir / f"{mode}.json").write_text(json.dumps({
            "summary": summ, "records": mode_recs[mode], "adversarial": mode_adv[mode],
        }, indent=2, default=str))

    pw = pairwise(mode_recs, "baseline") if "baseline" in mode_recs else []
    (out_dir / "summary.json").write_text(json.dumps({"meta": meta, "summaries": summaries, "pairwise": pw}, indent=2, default=str))
    report = build_report(meta, summaries, mode_recs, mode_adv)
    (out_dir / "results.md").write_text(report, encoding="utf-8")
    print("\n" + report + f"Raw results: {out_dir}")
    return out_dir


def main() -> None:
    execute(build_parser().parse_args())


if __name__ == "__main__":
    main()
