import json
from pathlib import Path

from app.context import build_context
from app.sql.execution import run_query
from eval.scoring import results_match

path = Path("/srv/eval/results/20261204-145051/baseline.json")
data = json.loads(path.read_text())
records = data if isinstance(data, list) else data.get("results", data.get("records", []))

ctx = build_context()

for qid in ["m06", "m10", "h03", "h08"]:
    item = next((x for x in records if x.get("id") == qid), None)

    if not item:
        print(f"\n{qid}: NOT FOUND")
        continue

    print(f"\n{'=' * 60}\n{qid}: {item['question']}")

    gold = run_query(item["gold_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10000)
    pred = run_query(item["predicted_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10000)

    print("\nGOLD:", gold.columns, gold.rows)
    print("\nPREDICTED:", pred.columns, pred.rows)
    print("\nMATCH:", results_match(gold.columns, gold.rows, pred.columns, pred.rows))
