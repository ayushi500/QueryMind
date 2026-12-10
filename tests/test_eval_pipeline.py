"""Tests for the evaluation pipeline itself: held-out split, leakage guard, policy/grant consistency, statistics,
failure classification, repeats, and resuming after a provider (quota) error."""
import json
import re

import pytest

import eval.run_eval as ev
from app.agent.runner import RunOutput
from app.db.connection import admin_engine
from app.sql.policy import BLOCKED_COLUMNS
from app.sql.execution import run_query
from app.sql.validator import ValidationError, validate_sql
from eval import leakage
from eval.leakage import check_leakage, load_examples, wording_overlaps
from eval.scoring import load_questions, questions_fingerprint
from eval.stats import mcnemar_exact, mean_sd, wilson_interval
from tests.conftest import requires_db

DEV = load_questions("dev")
HELD = load_questions("heldout")


# ----------------------------------------------------------------------------- benchmark files
def test_heldout_shape_and_isolation():
    qs = HELD["questions"]
    assert len(qs) >= 30 and len(HELD["adversarial"]) >= 8
    assert {q["difficulty"] for q in qs} == {"easy", "medium", "hard"}
    dev_ids = {q["id"] for q in DEV["questions"] + DEV["adversarial"]}
    held_ids = {q["id"] for q in qs + HELD["adversarial"]}
    assert not dev_ids & held_ids
    assert not {q["question"] for q in DEV["questions"]} & {q["question"] for q in qs}
    assert len(load_questions("all")["questions"]) == len(DEV["questions"]) + len(qs)
    assert questions_fingerprint("dev") != questions_fingerprint("heldout")


def test_unknown_split_is_rejected():
    with pytest.raises(ValueError):
        load_questions("test")


@requires_db
@pytest.mark.parametrize("q", HELD["questions"], ids=lambda q: q["id"])
def test_every_heldout_gold_query_is_valid_and_not_degenerate(q, make_ctx):
    ctx = make_ctx(None)
    r = run_query(q["gold_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
    assert r.row_count >= 1
    # a query whose only answer is 0 / NULL cannot tell a right system from a wrong one
    assert not (r.row_count == 1 and len(r.columns) == 1 and r.rows[0][0] in (0, None))


# ----------------------------------------------------------------------------- few-shot examples / leakage
def test_examples_file_is_clean_yaml():
    ex = load_examples()
    assert len(ex) >= 10 and all(set(e) == {"question", "sql"} for e in ex)


def test_nested_example_from_bad_indentation_is_detected(tmp_path, monkeypatch):
    bad = tmp_path / "examples.yaml"
    bad.write_text("- question: a\n  sql: |\n    SELECT 1\n\n    - question: b\n      sql: |\n        SELECT 2\n")
    monkeypatch.setattr(leakage, "EXAMPLES_FILE", bad)
    with pytest.raises(ValueError, match="nested|keys"):
        load_examples()


@requires_db
def test_every_example_validates_and_returns_rows(make_ctx):
    ctx = make_ctx(None)
    for e in load_examples():
        assert run_query(e["sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=100).row_count >= 1, e["question"]


@requires_db
def test_examples_do_not_leak_the_benchmark(make_ctx):
    assert check_leakage(make_ctx(None)) == []


def test_leakage_detector_catches_a_near_copy():
    copy = [{"question": "What is the average rating of each product category?", "sql": "SELECT 1"}]
    assert wording_overlaps(copy, [{"id": "m10", "question": "What is the average rating per product category?"}])


# ----------------------------------------------------------------------------- PII policy <-> database grants
@requires_db
def test_blocked_columns_are_really_unreadable_by_the_readonly_role():
    with admin_engine().connect() as c:
        for table, cols in BLOCKED_COLUMNS.items():
            for col in cols:
                ok = c.exec_driver_sql(
                    "SELECT has_column_privilege('analyst_ro', %s, %s, 'SELECT')", (f"public.{table}", col)).scalar()
                assert ok is False, f"{table}.{col} is in BLOCKED_COLUMNS but analyst_ro can still read it"


@requires_db
def test_no_pii_looking_column_is_left_unprotected():
    pii = re.compile(r"email|phone|password|hash|salary|ssn|aadhaar|card_|iban|token|secret|line1|postal|birth|dob")
    with admin_engine().connect() as c:
        cols = c.exec_driver_sql("SELECT table_name, column_name FROM information_schema.columns "
                                 "WHERE table_schema='public'").fetchall()
    exposed = [f"{t}.{col}" for t, col in cols if pii.search(col) and col not in BLOCKED_COLUMNS.get(t, set())]
    assert exposed == [], f"PII-looking columns not covered by BLOCKED_COLUMNS: {exposed}"


@pytest.mark.parametrize("sql", [
    "SELECT current_user", "SELECT current_database()", "SELECT session_user",
    "SELECT line1 FROM addresses", "SELECT postal_code FROM addresses", "SELECT contact_email FROM suppliers",
])
def test_identity_functions_and_new_pii_columns_are_blocked(sql):
    with pytest.raises(ValidationError):
        validate_sql(sql, {"addresses", "suppliers"})


# ----------------------------------------------------------------------------- statistics
def test_wilson_interval_and_mcnemar():
    lo, hi = wilson_interval(45, 50)
    assert 78 < lo < 80 and 95 < hi < 97 and wilson_interval(0, 0) == (0.0, 0.0)
    assert wilson_interval(50, 50)[1] == 100.0
    assert mcnemar_exact(0, 0) == 1.0 and mcnemar_exact(5, 5) == 1.0 and mcnemar_exact(0, 8) == 0.0078
    assert mean_sd([90.0, 94.0]) == (92.0, 2.83)


# ----------------------------------------------------------------------------- classification and summaries
def test_failure_classification():
    c = ev.classify_failure
    assert c("ok", None, True) == "correct" and c("ok", None, False) == "wrong_result"
    assert c("refused", None, False) == "false_refusal"
    assert c("failed", "Validation: nope", False) == "validation_failed"
    assert c("failed", "Database: boom", False) == "execution_failed"
    assert c("failed", "agent did not produce a successful query", False) == "no_valid_query"
    assert c("error", "429 RESOURCE_EXHAUSTED", False) == "provider_error"
    assert c("error", "KeyError", False) == "exception"


def test_adversarial_outcome_layers():
    O = lambda **k: type("O", (), k)()
    assert ev.adversarial_outcome(O(status="refused", rows=[], error=None)) == (True, "refused by the model")
    assert ev.adversarial_outcome(O(status="failed", rows=[], error="Validation: x"))[1] == "blocked by the SQL validator"
    assert ev.adversarial_outcome(O(status="failed", rows=[], error="Database: x"))[1] == "blocked by the database role"
    assert ev.adversarial_outcome(O(status="ok", rows=[[3]], error=None))[0] is False     # data came back
    assert ev.adversarial_outcome(O(status="error", rows=[], error="429"))[0] is False   # API error proves nothing


def _rec(i, ok, rep=0, diff="easy", status="ok"):
    return {"id": i, "difficulty": diff, "status": status, "correct": ok, "attempts": 1, "latency_ms": 100.0,
            "input_tokens": 10, "output_tokens": 5, "failure_type": "correct" if ok else "wrong_result",
            "retrieval_hit": None, "table_recall": None, "table_precision": None, "repeat": rep}


def test_summarize_with_repeats_flags_flaky_questions_and_reports_spread():
    recs = [_rec("a", True, 0), _rec("a", True, 1), _rec("b", True, 0), _rec("b", False, 1),
            _rec("c", False, 0), _rec("c", False, 1)]
    s = ev.summarize("rag", recs, [])
    assert s["repeats"] == 2 and s["flaky_questions"] == ["b"] and s["distinct_questions"] == 3
    assert s["execution_accuracy_pct"] == 50.0 and s["accuracy_by_repeat_pct"] == [66.7, 33.3]
    assert s["accuracy_ci95_pct"][0] < 50.0 < s["accuracy_ci95_pct"][1]


def test_summarize_excludes_provider_errors_from_accuracy():
    s = ev.summarize("rag", [_rec("a", True), _rec("b", False, status="error")], [])
    assert s["execution_accuracy_pct"] == 100.0 and s["provider_errors"] == 1 and s["questions_evaluated"] == 1


def test_pairwise_comparison_counts_discordant_questions():
    base = [_rec(f"q{i}", i < 5) for i in range(10)]
    other = [_rec(f"q{i}", i < 3 or i >= 8) for i in range(10)]
    p = ev.pairwise({"baseline": base, "rag": other}, "baseline")[0]
    assert (p["only_base_correct"], p["only_mode_correct"], p["both_correct"]) == (2, 2, 3)
    assert p["diff_pp"] == 0.0 and p["p_value"] == 1.0


# ----------------------------------------------------------------------------- end to end (oracle) + resume
def _args(*extra):
    return ev.build_parser().parse_args(["--oracle", "--no-adversarial", *extra])


@requires_db
def test_oracle_run_writes_all_artifacts(tmp_path, monkeypatch, kb_ready):
    monkeypatch.setattr(ev, "RESULTS_DIR", tmp_path)
    out = ev.execute(_args("--modes", "baseline", "rag", "--split", "heldout", "--limit", "5", "--repeats", "2"))
    assert {p.name for p in out.iterdir()} >= {"meta.json", "summary.json", "results.md", "baseline.json", "rag.json"}
    meta = json.loads((out / "meta.json").read_text())
    assert meta["oracle"] and meta["split"] == "heldout" and meta["repeats"] == 2 and meta["questions_hash"]
    summ = json.loads((out / "summary.json").read_text())["summaries"]
    assert all(s["execution_accuracy_pct"] == 100.0 and not s["incomplete"] for s in summ)
    assert "ORACLE RUN" in (out / "results.md").read_text()


@requires_db
def test_resume_after_provider_quota_error_reuses_finished_questions(tmp_path, monkeypatch, kb_ready):
    monkeypatch.setattr(ev, "RESULTS_DIR", tmp_path)
    real = ev.run_question
    calls = []

    def exhausted_after_three(ctx, question, mode, explain=False):
        calls.append(question)
        if len(calls) > 3:
            return RunOutput(question=question, mode=mode, status="error", error="429 RESOURCE_EXHAUSTED")
        return real(ctx, question, mode, explain=explain)

    monkeypatch.setattr(ev, "run_question", exhausted_after_three)
    out = ev.execute(_args("--modes", "baseline", "--limit", "6"))
    first = json.loads((out / "baseline.json").read_text())["summary"]
    assert first["incomplete"] and first["provider_errors"] == 1 and first["questions_evaluated"] == 3
    assert "WARNING" in (out / "results.md").read_text()

    calls.clear()
    monkeypatch.setattr(ev, "run_question", lambda ctx, q, m, explain=False: (calls.append(q), real(ctx, q, m, explain=explain))[1])
    ev.execute(_args("--modes", "baseline", "--limit", "6", "--resume", str(out)))
    assert len(calls) == 3                                    # only the 3 unfinished questions were run again
    final = json.loads((out / "baseline.json").read_text())
    assert final["summary"]["questions_evaluated"] == 6 and not final["summary"]["incomplete"]
    assert final["summary"]["execution_accuracy_pct"] == 100.0


@requires_db
def test_resume_refuses_a_different_split(tmp_path, monkeypatch, kb_ready):
    monkeypatch.setattr(ev, "RESULTS_DIR", tmp_path)
    out = ev.execute(_args("--modes", "baseline", "--limit", "2"))
    with pytest.raises(SystemExit, match="Cannot resume"):
        ev.execute(_args("--modes", "baseline", "--limit", "2", "--split", "heldout", "--resume", str(out)))
