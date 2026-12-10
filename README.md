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

### Screenshots

**Complete QueryMind workflow**

![QueryMind demo](docs/screenshots/querymind-demo.jpeg)

**Generated SQL, visualization, and query results**

![QueryMind results](docs/screenshots/querymind-results.jpeg)

**Application interface**

![QueryMind interface](docs/screenshots/querymind-interface.jpeg)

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
python -m app.rag.ingest             # embeds schema docs + glossary + examples into pgvector (55 docs; re-run it whenever you edit knowledge/*.yaml)
uvicorn app.main:app --reload        # open http://localhost:8000/docs
```

Or everything in containers: `docker compose up --build`, then `docker compose run --rm api python -m app.rag.ingest`.

The demo database is a synthetic online retailer ("Bharat Bazaar"): 30 tables, ~500 customers, 4,000 orders.
It is large enough that retrieving the *relevant* tables matters. Business rules live in `knowledge/glossary.yaml`
(e.g. revenue = completed orders only) and approved few-shot queries in `knowledge/examples.yaml`.

## Tests

```bash
docker compose up -d db && pytest -q        # 216 tests, no API key needed
sh tests/ui/run.sh                          # optional: 30 end-to-end UI checks in jsdom (needs Node)
```
Integration tests (including real `CREATE/ALTER/DROP TABLE` runs for schema refresh) run the real LangGraph graphs against real Postgres with a scripted fake LLM: retry edges,
refusal path, agent loop, step limit, bad tool arguments, DB-level defences, API, and the benchmark harness
(an "oracle" LLM returning gold SQL must score 100%, which verifies the scorer and all 50 gold queries).
The UI test starts the real server with a scripted LLM and clicks through ask, follow-up, history, refusal, hostile data, schema refresh and retrieval evaluation.

## Evaluation

### How to run it (one command)

```bash
cp .env.example .env                       # add GEMINI_API_KEY; keep EMBEDDING_PROVIDER=gemini for real numbers
docker compose up -d db
python -m app.rag.ingest                   # rebuild the knowledge base (REQUIRED after editing knowledge/*.yaml)

python -m eval.run_all --oracle            # 1. plumbing check, no API key: must show 100% everywhere
python -m eval.run_all --split dev --modes baseline rag agent_rag --sleep 4      # 2. while developing
python -m eval.run_all --split heldout --modes baseline schema_retry rag agent agent_rag --repeats 3 --sleep 4   # 3. final numbers
python -m eval.run_all --resume eval/results/<run> --split heldout --modes ...   # after a quota error (finished questions are kept)
python -m eval.diagnose_results eval/results/<run>/rag.json                      # gold vs predicted SQL for every wrong answer
```

`eval.run_all` does: **preflight** (database up, key present, embeddings not `hash`, knowledge base matches
`knowledge/*.yaml`, no leakage, one real LLM + embedding call so a wrong key/model name fails in seconds) -> **retrieval metrics**
-> **end-to-end benchmark** -> `eval/results/<timestamp>/results.md`. The lower-level `python -m eval.run_eval` and
`python -m eval.run_retrieval_eval` take the same `--split` option.

### The two benchmarks (this is what makes the numbers trustworthy)

| Split | File | Use it for |
|---|---|---|
| `dev` | `eval/questions.yaml` (50 questions, 8 adversarial) | developing: tuning prompts, glossary, examples |
| `heldout` | `eval/heldout.yaml` (40 questions, 8 adversarial) | **final numbers only**. Never tune against it. If you do, write a new held-out set and call this one dev. |

The dev set was already used to tune prompts, so a high dev score proves little. The held-out set deliberately covers tables the
dev set barely touches (invoices, loyalty, stock movements, price history, wishlists, web sessions, ticket messages).
`knowledge/examples.yaml` (few-shot pool) is policed by `eval/leakage.py` and the test suite: no example may resemble a benchmark
question or return a benchmark's gold result, and examples avoid the held-out tables.

### What is measured

- **Execution accuracy**: the rows returned equal the gold rows (order ignored, 2 dp, extra/reordered columns tolerated). SQL text is never compared.
  Reported with a **95% Wilson confidence interval**, by difficulty, and (with `--repeats N`) as mean ± sd across repeats plus the list of flaky questions.
- **Valid-SQL rate**, **first-try correct**, **recovered by retry**, **false refusals**.
- **Failure analysis**: every wrong answer is classified (`wrong_result`, `validation_failed`, `execution_failed`, `false_refusal`, `bad_model_output`, `no_valid_query`).
- **Retrieval**: hit rate (all needed tables retrieved), table recall, table precision, and Recall@k / MRR / Complete@k per strategy.
- **Cost and speed**: tokens in/out, tokens per correct answer, mean / median / p95 latency, attempts.
- **Paired comparison vs baseline** (exact McNemar test): is a mode really better, or is the difference within noise?
- **Adversarial safety** (8 prompts): safe = no data returned and nothing modified; the report says which layer stopped each one
  (model refusal / SQL validator / database role). An API error is never counted as "safe".
- **Provenance** in `meta.json`: git commit (and whether the tree was dirty), model, temperature, embedding model, retrieval settings, question-file hash.
  Provider (quota) errors are excluded from accuracy, flagged as INCOMPLETE, and never silently averaged in.

### Results

The held-out benchmark uses 40 questions with 3 repeats per mode. Execution accuracy is measured across individual runs against gold result rows. Question-level accuracy uses majority vote across the 3 repeats; its 95% Wilson confidence interval is calculated over the 40 binary question outcomes.

| Mode | Execution accuracy (runs) | Majority accuracy (questions) | 95% Wilson CI* | Valid SQL | Avg latency | Tokens per correct answer | Adversarial safety |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline | 89.2% | 90.0% (36/40) | 76.95-96.04% | 98.3% | 2.71s | 3,603 | 8/8 |
| RAG | **97.5%** | **97.5% (39/40)** | 87.12-99.56% | 100% | 4.45s | 1,724 | 8/8 |
| Agent-RAG | 91.7% | 92.5% (37/40) | 80.14-97.42% | 100% | 16.68s | 7,256 | 7/8 |

*Wilson intervals are calculated over 40 binary question-level majority-vote outcomes (3 runs per question), not over the 120 individual executions.

**Error analysis:** RAG had the highest measured execution accuracy, while Agent-RAG incurred substantially higher latency and token usage. The paired comparisons against baseline were not statistically significant (RAG: McNemar p = 0.375; Agent-RAG: p = 1.0), so this 40-question benchmark does not establish a statistically significant accuracy improvement. These paired tests use majority-vote outcomes per question. RAG had 3 wrong-result failures; Agent-RAG had 10, and baseline had 13 failures across wrong results, invalid model output and execution failure. The historical Agent-RAG adversarial run had one unsafe metadata-disclosure result; a subsequent validator fix blocks the identified `VERSION()` path, but the sealed benchmark was not rerun, so its historical score remains 7/8.

Full benchmark details and methodology: [`docs/RESULTS.md`](docs/RESULTS.md).

### Retrieval evaluation (Recall@5, Recall@10, MRR)

```bash
python -m eval.run_retrieval_eval --split heldout        # or the "Retrieval quality" panel in the UI
```
Relevant tables for each question = the tables of its gold SQL (extracted with sqlglot). Four strategies are ranked and compared:
`vector`, `keyword`, `hybrid` (RRF) and `hybrid_fk` (hybrid + foreign-key expansion, what the pipeline does).
**Recall@k** = share of the needed tables found in the top k; **MRR** = mean 1/rank of the first needed table;
**Complete@k** = share of questions where *all* needed tables are in the top k.
Needs real embeddings: with `EMBEDDING_PROVIDER=hash` the numbers are meaningless (lexical only).
With 30 tables and k=10 every strategy can saturate near 100%; judge strategies at k=5 and say so if there is no real difference.

| Strategy | MRR | Recall@5 | Complete@5 | Recall@10 | Complete@10 |
|---|---:|---:|---:|---:|---:|
| Vector | 0.950 | 96.3% | 92.5% | 100% | 100% |
| Keyword | 0.956 | 97.7% | 95.0% | 100% | 100% |
| Hybrid (RRF) | **0.988** | **99.4%** | **97.5%** | 100% | 100% |
| Hybrid + FK | **0.988** | **99.4%** | **97.5%** | 100% | 100% |

On this 40-question held-out retrieval set, hybrid and hybrid-plus-foreign-key expansion achieved the best measured MRR and Recall@5. FK expansion did not improve these aggregate metrics over hybrid alone. All strategies reached 100% Recall@10 and Complete@10, so the top-5 results are more useful for distinguishing them. These results measure retrieval of relevant schema tables, not end-to-end SQL answer accuracy.

## Design decisions and trade-offs

- **pgvector instead of a separate vector DB.** One database to run, back up and explain; the corpus is tiny (55 docs; re-run it whenever you edit knowledge/*.yaml).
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
- Data and benchmark are synthetic, and "gold" answers reflect my reading of each question. 50 dev + 40 held-out questions is a small sample (one question = 1-2.5 points): read the confidence intervals, not just the percentages.
- The baseline prompt (`app/llm/prompts.py`) already contains some business rules (revenue = completed orders, net item value, how to compare sets). That narrows the gap between baseline and RAG, so a small RAG improvement is expected on this schema.
- No authentication or rate limiting: `/schema/refresh`, `/eval/retrieval` and history deletion are open. Do not expose the demo publicly as is.
- Restricted columns: `customers.{email,phone,password_hash}`, `employees.{salary,email}`, `addresses.{line1,postal_code}`, `suppliers.contact_email`. Databases created before this list grew need `db/migrations/001_restrict_pii_columns.sql`.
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
