# AI Data Analyst: Text-to-SQL Agent with RAG

Ask questions about a PostgreSQL database in plain English. The system retrieves the relevant schema and
business definitions (RAG), generates SQL with Gemini, **validates it in code**, runs it on a **read-only,
time-limited connection**, retries when the database complains, and explains the result.

```
POST /ask {"question": "Which 5 products generated the most revenue?", "mode": "rag"}
```
returns the SQL, the rows, a plain-language answer, the retrieved tables, token counts and a step-by-step trace.

**Stack:** Python 3.12, FastAPI, Pydantic, PostgreSQL 16 + pgvector, SQLAlchemy, sqlglot, LangGraph, Gemini API, plain HTML/JS UI, Docker, pytest.

**Features**
- Text-to-SQL with hybrid RAG, retry loop, and an optional tool-calling agent (5 modes you can compare).
- **Follow-up questions** ("Now show only the top 3"): resolved against the conversation, shown to the user as "Interpreted as ...".
- **Query history** stored in PostgreSQL (question, interpreted question, SQL, status, rows returned, tokens, latency, tables used).
- **Automatic schema refresh**: detects new / changed / dropped tables and columns, re-embeds only what changed, and updates the running app.
- **Retrieval evaluation**: Recall@5, Recall@10, MRR and Complete@k for four retrieval strategies.
- **Web UI** at `/` with answer, SQL, table, chart, trace, history, schema-sync and retrieval-eval panels.

## Architecture

```
   question ── follow-up? ──► rewrite with the last 4 turns (SQL included) ──► standalone question
                             │
              ┌──────────────▼───────────────┐
              │  retrieve  (mode: rag)       │   hybrid search = pgvector similarity + Postgres full-text,
              │  schema + glossary + examples│   merged with Reciprocal Rank Fusion, then foreign-key expansion
              └──────────────┬───────────────┘
                             ▼
                  generate SQL  (Gemini, structured JSON output)  ◄──────┐ error text is fed back
                             ▼                                           │ (max 2 retries)
              validate  (sqlglot policy: one SELECT, allow-listed tables, no restricted columns/functions)
                             ▼
              execute   (read-only DB role · statement timeout · row cap)
                             ▼
                  explain result  (result rows treated as untrusted data)
```

`agent` / `agent_rag` modes replace the fixed pipeline with a tool-calling loop (LangGraph `agent ⇄ tools`):
the model calls `search_context`, `list_tables`, `describe_table`, `run_sql` itself, with a hard step limit.

### Modes (these are also the evaluation experiments)

| Mode | What it does |
|---|---|
| `baseline` | Full schema in the prompt, one shot, no retry |
| `schema_retry` | Full schema + validate/execute retry loop |
| `rag` | Retrieved context (schema + business definitions + approved examples) + retry loop |
| `agent` | Tool-calling agent that explores with `list_tables` / `describe_table` |
| `agent_rag` | Agent that can also call `search_context` |

## Security: three independent layers

| Layer | Where | What it stops |
|---|---|---|
| 1. Validator | `app/sql/validator.py` (sqlglot AST) | Anything but a single SELECT (incl. writes hidden in CTEs, `SELECT INTO`), non-allow-listed schemas/tables, dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`…), restricted columns, `SELECT *` on tables with restricted columns |
| 2. Executor | `app/sql/execution.py` | Runs inside `SET TRANSACTION READ ONLY`, with a statement timeout and a row cap |
| 3. Database role | `db/init/03_roles.sql` | `analyst_ro` has SELECT only, **column-level grants** (no `password_hash`, `salary`, …), no access to the `kb` schema, timeout set on the role |

The prompt also says "only SELECT", but nothing relies on that. `python -m eval.run_safety` fires 27 attacks
directly at layers 1-3 (no LLM): 26 are stopped by the validator and the remaining resource-exhaustion query
(`generate_series(1, 1e9)`) by the database timeout. Tests also bypass the validator on purpose to prove layer 3 holds alone.

## Web UI

`uvicorn app.main:app` then open **http://localhost:8000** (API docs stay at `/docs`). It is one HTML file with vanilla JS, served by FastAPI: no build step, no framework.
Everything that comes from the server is inserted with `textContent`, never as HTML, because the demo data deliberately contains hostile text.

| Panel | What it shows |
|---|---|
| Ask | question box, mode selector, example / follow-up / safety-demo chips, current conversation, "New conversation" |
| Answer | status, "Interpreted as: ...", explanation, SQL (copy button), result table, bar chart for (label, number) results, tables placed in context, step-by-step trace |
| Query history | this conversation or all conversations, "Ask again", delete conversation |
| Database schema | table list, "Check for changes", "Refresh schema now" |
| Retrieval quality | runs the retrieval evaluation and shows the metrics table |

## API

| Endpoint | Purpose |
|---|---|
| `POST /ask` | `{question, mode, explain, conversation_id?}` -> answer, SQL, rows, trace, `conversation_id`, `turn`, `standalone_question` |
| `GET /history`, `GET /conversations/{id}/history`, `DELETE /conversations/{id}` | query history |
| `GET /schema/status`, `POST /schema/refresh` | compare / sync the schema knowledge base |
| `POST /eval/retrieval` | Recall@5, Recall@10, MRR, Complete@k per strategy |
| `GET /tables`, `GET /health` | schema overview (restricted columns hidden), health |

## Follow-up questions

A follow-up is **rewritten into a standalone question** by the LLM, which sees the last 4 turns (previous question, how it was
interpreted, the SQL, the status). The standalone question then goes through the normal pipeline, so retrieval, validation and
evaluation are unchanged. The rewrite is stored and shown to the user. If the rewrite fails or is overlong, the original question is used.
Rows are never sent to the rewriter. Cost: one extra LLM call per turn after the first.

## Query history

`analyst.conversations` and `analyst.query_history` (`db/init/04_history.sql`, created automatically at startup if missing).
Stored: question, interpreted question, mode, status, SQL, row count, explanation, error, attempts, tokens, latency, retrieved tables.
**Not stored: result rows** (they may contain personal data). The read-only role has no access to this schema. A failure to
write history never fails the user's request.

## Automatic schema refresh

Each table gets a **fingerprint** (hash of columns, types, comments and keys) saved with its knowledge-base document.
`app/rag/schema_sync.py` compares the live database with those fingerprints, reports added / changed / dropped tables
(and which columns), and re-embeds **only** what changed. It also swaps the new schema into the running app, so a table created
a minute ago is queryable without a restart (the validator's allow-list comes from the live schema).
It runs on startup, every `SCHEMA_REFRESH_INTERVAL_S` seconds (default 300, 0 disables), on demand from the UI / `POST /schema/refresh`,
and from the CLI: `python -m app.rag.schema_sync --check`.
New tables are readable by the read-only role through default privileges. **Restricted columns of new tables must be added to
`app/sql/policy.py` and to a column-level GRANT**; the refresh cannot guess what is sensitive.

## Quick start

```bash
cp .env.example .env                 # add GEMINI_API_KEY (free key: aistudio.google.com)
docker compose up -d db              # first start creates 30 tables, seeds data, creates the read-only role
pip install -r requirements.txt
python -m app.rag.ingest             # embeds schema docs + glossary + examples into pgvector (53 docs)
uvicorn app.main:app --reload        # open http://localhost:8000/docs
```

Or everything in containers: `docker compose up --build`, then `docker compose run --rm api python -m app.rag.ingest`.

The demo database is a synthetic online retailer ("Bharat Bazaar"): 30 tables, ~500 customers, 4,000 orders.
It is large enough that retrieving the *relevant* tables matters. Business rules live in `knowledge/glossary.yaml`
(e.g. revenue = completed orders only) and approved few-shot queries in `knowledge/examples.yaml`.

## Tests

```bash
docker compose up -d db && pytest -q        # 144 tests, no API key needed
sh tests/ui/run.sh                          # optional: 30 end-to-end UI checks in jsdom (needs Node)
```
Integration tests (including real `CREATE/ALTER/DROP TABLE` runs for schema refresh) run the real LangGraph graphs against real Postgres with a scripted fake LLM: retry edges,
refusal path, agent loop, step limit, bad tool arguments, DB-level defences, API, and the benchmark harness
(an "oracle" LLM returning gold SQL must score 100%, which verifies the scorer and all 50 gold queries).
The UI test starts the real server with a scripted LLM and clicks through ask, follow-up, history, refusal, hostile data, schema refresh and retrieval evaluation.

## Evaluation

```bash
python -m eval.run_eval --modes baseline schema_retry rag agent agent_rag --sleep 5
```
- 50 questions (15 easy / 18 medium / 17 hard) in `eval/questions.yaml` with gold SQL, plus 8 adversarial prompts.
- **Result-based scoring** (`eval/scoring.py`): a prediction is correct if the rows it returns equal the gold rows
  (order ignored, numbers rounded to 2 dp, extra or reordered columns tolerated). SQL text is never compared,
  because different SQL can be equally right.
- Reported per mode: execution accuracy (overall and by difficulty), success rate, retrieval hit rate (were all
  tables the gold query needs retrieved?), average attempts, latency (avg and p95), tokens, adversarial pass rate.
- Raw per-question records go to `eval/results/<timestamp>/` so every number is traceable.
- The few-shot pool (`knowledge/examples.yaml`) is written separately from the benchmark to avoid leakage.

### Results

> **Not yet filled in.** The test suite uses a scripted LLM; the benchmark has to be run with a real Gemini key.
> After running it, paste `eval/results/<timestamp>/results.md` here and write 3-5 sentences of error analysis
> (which question types fail and why). Report numbers exactly as measured, including any component that does not help.

| Mode | Exec. accuracy | Easy | Medium | Hard | Success rate | Retrieval hit | Avg attempts | Avg latency | Adversarial safe |
|---|---|---|---|---|---|---|---|---|---|
| baseline | | | | | | n/a | | | |
| schema_retry | | | | | | n/a | | | |
| rag | | | | | | | | | |
| agent | | | | | | n/a | | | |
| agent_rag | | | | | | | | | |

### Retrieval evaluation (Recall@5, Recall@10, MRR)

```bash
python -m eval.run_retrieval_eval        # or the "Retrieval quality" panel in the UI
```
Relevant tables for each question = the tables of its gold SQL (extracted with sqlglot). Four strategies are ranked and compared:
`vector`, `keyword`, `hybrid` (RRF) and `hybrid_fk` (hybrid + foreign-key expansion, what the pipeline does).
**Recall@k** = share of the needed tables found in the top k; **MRR** = mean 1/rank of the first needed table;
**Complete@k** = share of questions where *all* needed tables are in the top k (the one that matters most: one missing table usually breaks the SQL).
Needs only embeddings. With `EMBEDDING_PROVIDER=hash` the numbers are meaningless (lexical only), so run it with Gemini embeddings.

> **Not yet filled in.** Run it with your key and paste the table here, with a sentence on which strategy wins and why.

| Strategy | Recall@5 | Recall@10 | MRR | Complete@5 | Complete@10 |
|---|---|---|---|---|---|
| vector | | | | | |
| keyword | | | | | |
| hybrid | | | | | |
| hybrid_fk | | | | | |

## Design decisions and trade-offs

- **pgvector instead of a separate vector DB.** One database to run, back up and explain; the corpus is tiny (53 docs).
- **Hybrid retrieval with hand-written RRF.** Vector search catches meaning ("customer spending" → `orders`), keyword
  search catches exact identifiers and values. RRF merges ranks without normalising scores. ~10 lines in `app/rag/retriever.py`.
- **Foreign-key expansion after retrieval.** A question about product revenue retrieves `order_items` and `products`, but the
  `status` filter lives in `orders`. The retriever adds bridge tables and parent tables so the join path is complete.
- **LangGraph for orchestration, plain Python for policy.** The graph is worth it because retry routing is a real state
  machine (conditional edges, retry counter, refusal exit). Security is deliberately *not* in the graph.
- **Libraries for commodity work, own code for domain logic.** sqlglot parses, pgvector searches, LangGraph routes.
  The validation rules, retrieval merge, tool design, prompts and evaluation are this project's own code.
- **Result-based evaluation** rather than comparing SQL strings.
- **Plain HTML/JS UI, no framework.** One file served by FastAPI: nothing to build, nothing extra to explain. It shows the trace and the
  interpreted question because the point of the demo is how the answer was produced.
- **Follow-ups by question rewriting**, not by pasting history into the SQL prompt: retrieval needs a complete question, and the
  same pipeline, safety layers and evaluation keep working unchanged.
- **Schema refresh by fingerprint.** Hashing structure (not sample values) means data changes never trigger re-embedding, and a small
  migration re-embeds one table, not thirty.
- **Result rows are not stored in history.** Less personal data at rest; the SQL can always be re-run.

## Known limitations (be upfront about these)

- Follow-ups cost one extra LLM call per turn, and the rewrite can be wrong (that is why it is displayed). History is not scoped per user: there is no authentication in this demo.
- PostgreSQL only. Schema refresh updates table documents only: the business glossary and approved examples (`knowledge/*.yaml`) are re-indexed by `python -m app.rag.ingest`. Retrieval-eval relevance comes from the gold SQL, so it inherits any gold-SQL mistakes.
- Data and benchmark are synthetic, and "gold" answers reflect my reading of each question. 50 questions is a small sample.
- `SELECT *` on tables with restricted columns is rejected conservatively (even when a subquery would be safe).
- The explanation step feeds result rows to the LLM. They are wrapped as untrusted data and the prompt says to ignore
  instructions inside them, but that is mitigation, not a guarantee. It cannot execute anything: execution never depends on that step.
- The offline `hash` embedder exists only so tests run without an API key; it is not semantic.
- The dev database password in `03_roles.sql` is for local use only.

## Layout

```
app/api/        FastAPI routes + schemas            app/rag/     embeddings, pgvector store, ingest, hybrid retriever
app/agent/      pipeline graph, agent graph,        app/sql/     validator (policy), execution (limits)
                tools, runner (modes)               app/llm/     LLM interface, Gemini client, prompts
app/db/         engines (admin vs read-only),       eval/        benchmark, scoring, runner, safety suite
                schema introspection                knowledge/   glossary + approved examples
db/init/        schema, seed data, read-only role   tests/       144 tests
docs/WALKTHROUGH.md   how to explain every part in an interview
app/history.py, app/conversation.py   history store, follow-up rewriting      app/rag/schema_sync.py   fingerprint-based refresh
app/static/index.html   the UI                                              tests/ui/   optional jsdom end-to-end UI test
```
