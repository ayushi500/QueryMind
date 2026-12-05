# Walkthrough: how to explain this project

Read the code in the order below. Do not add this project to your resume until you can explain every
section out loud without reading. Interviewers go for the weakest part of what you list.

## 60-second pitch

"It's a Text-to-SQL agent. A user asks a business question in English; the system retrieves the relevant
tables and business definitions from a pgvector knowledge base, asks Gemini for a SQL query, validates that
query in code with sqlglot, runs it on a read-only, time-limited Postgres role, and retries with the error
message if the database rejects it. I built three safety layers because I don't trust the model to follow
'only write SELECT', and I evaluated five modes on a 50-question benchmark by comparing query results, not SQL text."

## Reading order (about 2 hours)

1. `db/init/01_schema.sql`, `03_roles.sql`: the data and the read-only role.
2. `app/sql/validator.py` then `execution.py`: the safety core. Most interview questions land here.
3. `app/db/schema_info.py`: how schema, comments and allowed values are extracted.
4. `app/rag/retriever.py`, `store.py`, `ingest.py`: hybrid retrieval and RRF.
5. `app/llm/prompts.py`, `gemini.py`: what the model is told and how requests are translated.
6. `app/agent/pipeline.py`: the LangGraph state machine. Draw it on paper.
7. `app/agent/tools.py`, `agent_graph.py`: the tool-calling agent.
8. `eval/scoring.py`, `run_eval.py`: how correctness is measured.
9. `tests/test_integration.py`: it documents the behaviour you promise.

## Request flow (mode `rag`)

1. `POST /ask` → `routes.ask` → `runner.run_question`.
2. **retrieve**: embed the question; for each of schema/glossary/example docs run vector search and full-text
   search, merge with RRF, keep top-k; then add bridge/parent tables via foreign keys.
3. **generate**: prompt = schema + definitions + examples + question; Gemini returns JSON `{sql, refusal}`.
4. **validate**: sqlglot parses the SQL; policy checks run on the syntax tree.
5. **execute**: read-only transaction, statement timeout, fetch at most `max_rows + 1` rows.
6. If steps 4/5 fail and retries remain: go back to generate with the previous SQL and the error text.
7. **explain**: Gemini summarises the rows (rows are wrapped in `<data>` and treated as untrusted).

## The four newer features, in one paragraph each

**Follow-ups.** `app/conversation.py`. Load the last 4 turns from Postgres, ask the LLM to rewrite the new question into a standalone one
(it sees earlier questions and their SQL, never result rows), run the normal pipeline on that, store both versions. Falls back to the original
question if the rewrite fails. The UI shows "Interpreted as ...", so a wrong rewrite is visible.

**Query history.** `app/history.py`, `db/init/04_history.sql`. Two tables; the turn number is computed in the INSERT and a unique constraint plus one retry
handles two simultaneous requests. Rows are not stored. The tables are created idempotently at startup so old databases are upgraded.

**Schema refresh.** `app/rag/schema_sync.py`. `fingerprint()` hashes structure; the knowledge base stores it. `compute_diff()` yields added / dropped /
changed (with column-level detail); `apply_diff()` re-embeds only added and changed tables; `refresh_context()` swaps the new schema into the running
app by assigning whole new objects (so concurrent requests never see a half-updated schema).

**Retrieval evaluation.** `app/rag/evaluation.py`. Recall@k, reciprocal rank, Complete@k over the 50 benchmark questions with four strategies.
Each question is embedded once and reused for all strategies.

## Likely questions and honest answers

**How do follow-ups work?** I rewrite the follow-up into a standalone question using the last few turns (including the previous SQL), then run the usual
pipeline. I chose this over adding history to the SQL prompt because retrieval needs a complete question. Trade-offs: one more LLM call per turn, and the
rewrite can be wrong, so I show "Interpreted as ..." and fall back to the original on failure.

**Why not store the results in history?** They may contain personal data and grow without bound. The SQL and row count are enough to understand and re-run a query.

**How does automatic schema refresh work?** A fingerprint per table (columns, types, comments, keys; not data). Compare with the fingerprints stored in the knowledge
base to find added, dropped and changed tables, and re-embed only those. It runs at startup, on a timer, on demand and from the CLI, and it updates the live
allow-list so new tables work without a restart. Limitation: it cannot know which new columns are sensitive; that stays a policy decision.

**What is Recall@k, and what is MRR?** Recall@k: of the tables the correct SQL needs, what fraction appear in the top k retrieved. MRR: the average of 1/rank of
the first needed table. I also report Complete@k (all needed tables in the top k) because a single missing table usually breaks the query.

**Why compare four strategies?** To check that each added piece earns its place: vector only, keyword only, hybrid with RRF, hybrid plus foreign-key expansion.
If hybrid does not beat the best single method on my data, I say so.

**Why did you rely on the question's tables from the gold SQL?** It gives an objective relevance label without hand-labelling, but it inherits mistakes in the gold SQL
and counts only tables that this particular query uses.

**Why validate in code when the prompt says "only SELECT"?** A prompt is a request, not a control. The model can be
tricked (prompt injection) or just be wrong. The validator is deterministic, and the DB role is a second control
that works even if the validator has a bug.

**Why both a validator and a read-only role?** Defence in depth. The validator gives helpful error messages the model
can learn from and blocks things a role cannot (e.g. `SELECT *` including restricted columns, dangerous functions).
The role guarantees that even a validator bypass cannot write or read restricted columns. I tested the role alone.

**What does sqlglot do, and what did you write?** sqlglot parses SQL into a syntax tree. The policy is mine:
single statement, SELECT root, forbidden node types anywhere in the tree (catches `WITH d AS (DELETE ...)`),
allow-listed tables with CTE names recognised, forbidden functions, restricted columns resolved through aliases.

**What is RRF and why use it?** Reciprocal Rank Fusion: each ranked list gives a document `1/(60 + rank)`; sum across
lists. It combines vector and keyword rankings without normalising their incompatible scores, and rewards documents
that both methods rank well. I wrote it myself (`rrf()`), about ten lines.

**Why hybrid and not just vectors?** Embeddings match meaning but can miss exact names/values; full-text matches exact
tokens. Together they cover both. I did not claim a measured gain until the evaluation shows one.

**Why do you need RAG at all?** With 30 tables the prompt would work, but it costs more tokens and puts irrelevant tables
in front of the model. The benchmark compares `schema_retry` (full schema) with `rag` to measure whether retrieval
helps. If it doesn't, I report that.

**Why foreign-key expansion?** Retrieval is by text similarity, but SQL needs a connected join path. For "top products
by revenue" it finds `order_items` and `products`, while the `status = 'completed'` filter is in `orders`.

**Why LangGraph?** The pipeline is a state machine with conditional edges: validation failure and execution failure
both route back to generation until a retry counter runs out; refusal exits early. LangGraph makes that explicit
and traceable. A while-loop would work too; the graph buys clarity and a per-step trace, not extra capability.
Policy and safety are intentionally outside the graph.

**Pipeline vs agent?** The pipeline always retrieves, generates, validates, executes. The agent decides which tools
to call. The pipeline is cheaper and more predictable; the agent can explore unfamiliar schemas but costs more
tokens and latency. The benchmark compares them.

**How do you evaluate?** Run the gold SQL and the predicted SQL; compare result sets (order-insensitive, numbers rounded,
extra columns tolerated). Metrics: execution accuracy by difficulty, success rate, retrieval hit rate, retries, latency, tokens,
adversarial pass rate. Limitations: 50 questions, synthetic data, my own definition of "correct".

**How does it handle a hallucinated column?** Postgres returns `column "x" does not exist`; that message goes back to
the model in the retry prompt. After the retry budget it fails cleanly with the last error.

**How do you handle prompt injection?** Two different risks. (1) Injection that tries to make the model run bad SQL:
stopped by the validator and the DB role regardless of what the model says. (2) Injection inside result rows (the seed
data contains reviews and a product description with injected instructions) aimed at the explanation step: rows are
wrapped as untrusted data and the prompt says to ignore instructions in them. That is mitigation, not proof.

**What went wrong while building it?** Two real bugs found by tests: (1) `LIKE '%x%'` crashed because psycopg treats `%`
as a placeholder even with no parameters, so I escape it before execution; (2) the row cap injected `LIMIT 200`, so the database
returned exactly 200 rows and truncation could never be detected; I now request one extra row. A third thing: my first seed data had no product
below its reorder level, so one benchmark question returned nothing; I fixed the data.

**How would you scale to 1,000 tables?** Retrieval already narrows context; I'd add table-level embeddings from richer
descriptions, a reranker, caching of retrieved context, and per-tenant schemas/roles.

**What would you improve next?** Conversation memory, a reranker with measured gain, query cost estimation with `EXPLAIN`
before running, a UI, and a larger benchmark with human-reviewed gold answers.

## Library vs your own code (say this plainly)

Libraries: FastAPI, Pydantic, SQLAlchemy, psycopg, sqlglot (parsing), pgvector (similarity search), LangGraph
(orchestration), google-genai (API client). Own code: validation policy, restricted-column logic, execution limits,
schema-to-document conversion, retrieval merge (RRF) and FK expansion, prompts, tool design, scorer, benchmark and tests.
"I used standard tools for commodity work and wrote the parts specific to this problem."

## Before you apply with this on your resume

- Run the benchmark AND the retrieval evaluation with your own Gemini key and fill in both README tables with the real numbers.
- Re-run it once; LLM results vary a little, so report what you see, not the best run.
- Be able to answer "what fails and why" using the files in `eval/results/`.
