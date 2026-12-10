# What changed (Dec 2026 review + fixes)

## Do these 4 things after unzipping (in order)
1. **Rotate your Gemini key** if the old zip was shared anywhere (it contained your real `.env`). This package has none: `cp .env.example .env` and add a key.
2. **Existing database?** Apply the PII migration once:
   `docker compose exec -T db psql -U postgres -d shop < db/migrations/001_restrict_pii_columns.sql`
   (a brand-new `docker compose down -v && docker compose up -d db` does it automatically).
3. **Rebuild the knowledge base** (the corrected `knowledge/examples.yaml` only takes effect after this):
   `python -m app.rag.ingest` - with `EMBEDDING_PROVIDER=gemini` in `.env`.
4. `python -m eval.run_all --oracle` (must be all green, no key needed), then see "Evaluation" in the README.

## Bugs fixed
| Problem | Fix |
|---|---|
| `knowledge/examples.yaml` was malformed: the last example was nested inside the previous one's SQL (11 examples, one corrupted) | Rewritten as 12 valid examples; a loader check + test now reject bad indentation |
| Few-shot examples were near-copies of benchmark questions (e.g. "average rating of each product category" = m10), contradicting the README | New examples on unrelated topics; `eval/leakage.py` + tests fail if an example resembles a benchmark question or returns a benchmark's gold result |
| Agent returned `status=failed` (with rows present and a contradictory message) if the model asked for another tool call after a successful query | The validated result is kept; run ends with a plain fallback answer and a trace note |
| `addresses.line1`, `addresses.postal_code`, `suppliers.contact_email` were readable (customer email was hidden, home address was not) | Added to `BLOCKED_COLUMNS`, column-level GRANTs and a migration; a test compares the policy with the real DB grants and flags any PII-looking column left unprotected |
| `current_user`, `current_database()` etc. passed the validator | Added to the forbidden functions |
| UI test fake looked for the old prompt marker `NEW QUESTION:` (4 UI failures); one test checked a lower-case string | Fixed both |
| Dockerfile ran as root and shipped `tests/`; eval results written in the container were lost | Non-root user, no tests in image, `./eval/results` volume |

## Evaluation pipeline (new / rewritten)
- `python -m eval.run_all`: preflight -> retrieval metrics -> benchmark -> `results.md`. `--oracle` verifies the setup without an API key.
- **Held-out benchmark** `eval/heldout.yaml` (40 questions + 8 adversarial, gold SQL verified non-empty and non-degenerate). Use `--split dev` while tuning, `--split heldout` for citable numbers.
- Metrics added: 95% Wilson CIs, mean ± sd over `--repeats`, flaky-question list, first-try vs recovered-by-retry, false refusals, failure classification,
  table recall/precision, tokens per correct answer, median/p95 latency, paired McNemar test vs baseline, adversarial outcome by layer.
- Results record commit (+dirty flag), model, temperature, embedding model, retrieval settings, question-file hash.
- `--resume DIR` continues after quota errors; provider errors are excluded from accuracy and flagged INCOMPLETE (previously they silently produced 0% / 18% runs).
- Preflight blocks runs with a placeholder key, `EMBEDDING_PROVIDER=hash`, a stale knowledge base, leaked examples, or a failing LLM/embedding call.
- `eval/diagnose_results.py` is now a CLI for gold-vs-predicted error analysis (it had a hard-coded path).
- Old runs moved to `eval/results/_legacy_pre_fix/` with a note: do not quote them.

## Tests: 152 -> 216 pytest (all pass on PostgreSQL 16 + pgvector), UI 30/30
Each new guard was checked by re-introducing the bug it protects against (the test fails, then passes when restored).

## NOT changed (on purpose, your call)
- Prompts (`app/llm/prompts.py`) still contain business rules (revenue, net value, set comparisons) that were written while looking at the dev questions.
  The held-out set is how you find out whether they generalise.
- No authentication / rate limiting on the API.
- I could not call Gemini from my environment: no accuracy number in this package comes from a real model run. Run the held-out command yourself.
