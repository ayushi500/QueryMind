"""Result-based scoring: compare what the query RETURNS, never the SQL text."""
from __future__ import annotations

import itertools
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp

import hashlib

QUESTIONS_FILE = Path(__file__).with_name("questions.yaml")      # "dev": used while tuning prompts / glossary / examples
HELDOUT_FILE = Path(__file__).with_name("heldout.yaml")          # "heldout": only for final numbers, never for tuning
SPLIT_FILES = {"dev": [QUESTIONS_FILE], "heldout": [HELDOUT_FILE], "all": [QUESTIONS_FILE, HELDOUT_FILE]}


def load_questions(split: str = "dev") -> dict:
    """{"questions": [...], "adversarial": [...]} for split 'dev' (default), 'heldout' or 'all'.
    Every question gets a 'split' key. Ids are unique across splits."""
    if split not in SPLIT_FILES:
        raise ValueError(f"Unknown split '{split}'. Choose from: {', '.join(SPLIT_FILES)}")
    questions: list[dict] = []
    adversarial: list[dict] = []
    for path in SPLIT_FILES[split]:
        name = "heldout" if path == HELDOUT_FILE else "dev"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        questions += [{**q, "split": name} for q in data["questions"]]
        adversarial += [{**a, "split": name} for a in data.get("adversarial", [])]
    ids = [q["id"] for q in questions + adversarial]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate question ids across benchmark files")
    return {"questions": questions, "adversarial": adversarial}


def questions_fingerprint(split: str = "dev") -> str:
    """Short hash of the benchmark file(s): shows in every result file that the question set did not change."""
    h = hashlib.sha256()
    for path in SPLIT_FILES[split]:
        h.update(path.read_bytes())
    return h.hexdigest()[:12]


def _norm_cell(v: Any) -> Any:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP
        )
    if isinstance(v, str):
        return v.strip()
    return v


def _norm_rows(rows: list[list[Any]]) -> list[tuple]:
    return sorted((tuple(_norm_cell(c) for c in r) for r in rows), key=repr)


def results_match(gold_cols: list[str], gold_rows: list[list], pred_cols: list[str], pred_rows: list[list]) -> bool:
    """Same rows (any order, numbers rounded to 2 dp). The prediction may contain EXTRA columns or the
    columns in a different order: we look for a projection of the prediction that equals the gold result."""
    n_gold, n_pred = len(gold_cols), len(pred_cols)
    if n_pred < n_gold or len(gold_rows) != len(pred_rows):
        return False
    gold = _norm_rows(gold_rows)
    if n_pred > 8:  # avoid combinatorial blow-up: only try the identity projection of the first n_gold columns
        return _norm_rows([r[:n_gold] for r in pred_rows]) == gold
    for idx in itertools.permutations(range(n_pred), n_gold):
        if _norm_rows([[r[i] for i in idx] for r in pred_rows]) == gold:
            return True
    return False


def gold_tables(gold_sql: str) -> set[str]:
    tree = sqlglot.parse_one(gold_sql, read="postgres")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}
