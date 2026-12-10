"""One command for the whole evaluation: preflight -> retrieval metrics -> end-to-end benchmark -> report.

    python -m eval.run_all --split dev     --repeats 1                 # while developing
    python -m eval.run_all --split heldout --repeats 3 --sleep 4       # final, citable numbers (free-tier friendly)
    python -m eval.run_all --oracle                                     # verify the setup without any API key
    python -m eval.run_all --resume eval/results/<run>                  # continue after a quota error

Add --reingest to rebuild the knowledge base from knowledge/*.yaml first (needed after editing them).
"""
from __future__ import annotations

import json
import sys

from eval import run_eval
from eval.preflight import print_preflight, run_preflight


def main() -> None:
    ap = run_eval.build_parser()
    ap.add_argument("--reingest", action="store_true", help="rebuild the knowledge base from schema + knowledge/*.yaml first")
    ap.add_argument("--skip-retrieval", action="store_true", help="skip the retrieval-only metrics")
    ap.add_argument("--no-smoke-test", action="store_true", help="skip the one-call LLM/embedding check")
    args = ap.parse_args()

    if args.reingest and not args.oracle:
        from app.rag.ingest import ingest
        print(f"Re-ingesting the knowledge base... {ingest()} documents")

    ctx = run_eval.build_context() if not args.oracle else None
    if args.oracle:
        from app.rag.embeddings import HashEmbedder
        from eval.oracle import OracleLLM
        ctx = run_eval.build_context(llm=OracleLLM("all"), embedder=HashEmbedder())

    print("== Preflight")
    if not print_preflight(run_preflight(ctx, args.oracle, smoke=not args.no_smoke_test)):
        sys.exit("\nPreflight failed: fix the [FAIL] items above, then run again. (No API quota was spent on the benchmark.)")

    if not args.skip_retrieval and not args.oracle:
        print("\n== Retrieval metrics")
        from eval import run_retrieval_eval
        run_retrieval_eval.run(split=args.split)

    print("\n== End-to-end benchmark")
    out = run_eval.execute(args)
    print(f"\nDone. Report: {out / 'results.md'}")
    summ = json.loads((out / "summary.json").read_text())["summaries"]
    if any(s["incomplete"] for s in summ):
        sys.exit(f"Some modes are INCOMPLETE (provider errors). Continue with:\n  python -m eval.run_all --resume {out} "
                 f"--split {args.split} --modes {' '.join(args.modes)}")


if __name__ == "__main__":
    main()
