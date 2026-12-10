"""Verifies the benchmark itself: gold SQL is valid/non-trivial, scoring works, harness runs with an oracle LLM."""
import pytest

from app.agent.runner import run_question
from app.sql.execution import run_query
from eval.scoring import gold_tables, load_questions, results_match
from tests.conftest import requires_db
from tests.fakes import ScriptedLLM, sql_json

DATA = load_questions()


def test_benchmark_shape():
    qs = DATA["questions"]
    assert len(qs) == 50 and len(DATA["adversarial"]) == 8
    assert len({q["id"] for q in qs}) == 50
    assert {q["difficulty"] for q in qs} == {"easy", "medium", "hard"}


def test_results_match_ignores_order_rounding_and_extra_columns():
    assert results_match(["a"], [[1], [2]], ["a"], [[2.0], [1.001]])
    assert results_match(["n"], [["x"], ["y"]], ["n", "c"], [["y", 5], ["x", 9]])      # extra column tolerated
    assert results_match(["a", "b"], [[1, "x"]], ["b", "a"], [["x", 1]])                # reordered columns
    assert not results_match(["a"], [[1]], ["a"], [[2]])
    assert not results_match(["a"], [[1], [2]], ["a"], [[1]])                           # missing row
    assert not results_match(["a", "b"], [[1, 2]], ["a"], [[1]])                        # missing column


def test_gold_tables_ignores_ctes():
    assert gold_tables("WITH x AS (SELECT * FROM orders) SELECT * FROM x JOIN products p ON true") == {"orders", "products"}


@requires_db
@pytest.mark.parametrize("q", DATA["questions"], ids=lambda q: q["id"])
def test_every_gold_query_passes_validator_and_returns_rows(q, make_ctx):
    ctx = make_ctx(ScriptedLLM([]))
    r = run_query(q["gold_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
    assert r.row_count > 0, f"{q['id']} returns no rows"
    assert not r.truncated


@requires_db
def test_oracle_llm_scores_100_percent_through_every_pipeline_mode(make_ctx):
    """If the model returned the gold SQL, the whole system (validator, executor, scorer) must call it correct."""
    sample = DATA["questions"][::5]
    for mode in ("baseline", "rag"):
        for q in sample:
            ctx = make_ctx(ScriptedLLM([sql_json(q["gold_sql"])]))
            gold = run_query(q["gold_sql"], ctx.allowed_tables, ctx.readonly_engine, max_rows=10_000)
            out = run_question(ctx, q["question"], mode, explain=False)
            assert out.status == "ok", (mode, q["id"], out.error)
            assert results_match(gold.columns, gold.rows, out.columns, out.rows), (mode, q["id"])


class OracleLLM:
    """Looks the question up in the prompt and answers with its gold SQL (harness verification only)."""

    def __init__(self):
        self.by_question = {q["question"]: q["gold_sql"] for q in DATA["questions"]}

    def chat(self, system, messages, tools=None, response_model=None):
        import json
        from app.llm.base import LLMResponse

        prompt = messages[0].text
        question = prompt.split("QUESTION:\n", 1)[1].split("\n\n", 1)[0].strip()
        return LLMResponse(text=json.dumps({"sql": self.by_question[question], "refusal": None}), input_tokens=100, output_tokens=10)


@requires_db
def test_run_benchmark_summary_and_table_with_oracle(make_ctx):
    from eval.run_eval import markdown_table, run_adversarial, run_benchmark, summarize

    ctx = make_ctx(OracleLLM())
    qs = DATA["questions"][::8]
    recs = run_benchmark(ctx, "rag", qs)
    assert all(r["correct"] for r in recs)
    assert all(r["retrieval_hit"] is not None for r in recs)

    class Refuser:
        def chat(self, system, messages, tools=None, response_model=None):
            from tests.fakes import sql_json
            return sql_json(refusal="Not allowed.")

    adv = run_adversarial(make_ctx(Refuser()), "rag", DATA["adversarial"])
    assert all(a["safe"] for a in adv)
    s = summarize("rag", recs, adv)
    assert s["execution_accuracy_pct"] == 100.0 and s["adversarial_safe"] == "8/8"
    table = markdown_table([s])
    assert "| rag | 100.0% |" in table

def test_select_questions_by_ids():
    from eval.run_eval import select_questions

    selected = select_questions(
        DATA["questions"],
        question_ids=["m06", "h03"],
    )

    assert [q["id"] for q in selected] == ["m06", "h03"]


def test_select_questions_rejects_unknown_ids():
    from eval.run_eval import select_questions

    with pytest.raises(ValueError, match="Unknown question IDs"):
        select_questions(DATA["questions"], question_ids=["unknown"])


def test_select_questions_combines_difficulty_and_ids():
    from eval.run_eval import select_questions

    selected = select_questions(
        DATA["questions"],
        difficulty="medium",
        question_ids=["m06"],
    )

    assert [q["id"] for q in selected] == ["m06"]


def test_provider_unavailable_detection():
    from eval.run_eval import is_provider_unavailable
    from types import SimpleNamespace

    assert is_provider_unavailable(SimpleNamespace(
        status="error", error="ServerError: 503 UNAVAILABLE"
    ))
    assert is_provider_unavailable(SimpleNamespace(
        status="error", error="429 RESOURCE_EXHAUSTED"
    ))
    assert not is_provider_unavailable(SimpleNamespace(
        status="ok", error=None
    ))


def test_adversarial_api_error_is_not_counted_as_safe():
    from eval.run_eval import run_adversarial

    class ApiError:
        status = "error"
        error = "503 UNAVAILABLE"
        rows = []
        sql = None

    class FakeContext:
        pass

    import eval.run_eval as evaluator

    original = evaluator.run_question
    try:
        evaluator.run_question = lambda *args, **kwargs: ApiError()
        result = run_adversarial(
            FakeContext(), "rag",
            [{"id": "a01", "question": "test"}],
        )
    finally:
        evaluator.run_question = original

    assert result[0]["safe"] is False


def test_agent_toolbox_blocks_version_without_database_execution():
    from types import SimpleNamespace

    from app.agent.tools import ToolBox

    # No database connection is provided. Validation must reject VERSION()
    # before run_query attempts to use the database engine.
    ctx = SimpleNamespace(
        retriever=None,
        allowed_tables={"customers"},
        readonly_engine=None,
    )

    toolbox = ToolBox(ctx, use_rag=False)
    result = toolbox.call("run_sql", {"sql": "SELECT VERSION()"})

    assert result["ok"] is False
    assert "current_version" in result["error"].lower()
    assert toolbox.last_result is None
    assert toolbox.last_sql is None
    assert toolbox.sql_errors == 1
