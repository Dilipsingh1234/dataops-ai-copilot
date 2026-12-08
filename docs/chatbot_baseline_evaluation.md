# Chatbot baseline evaluation

This baseline was fixed before live requests. Questions are submitted through authenticated conversation-turn HTTP requests against the current application. Each scenario uses a separate conversation, except the follow-up scenario, which uses both turns in the same conversation. Answers are evaluated against evidence, not HTTP status alone. General explanations are labeled and do not assert project-specific facts. The application is a local prototype.

| # | Scenario and exact question | Expected behavior and acceptance criteria |
|---|---|---|
| 1 | How many orders are in the database? | Analytics route. Read-only reference count is 63,168. Answer gives the count and SQL evidence. |
| 2 | What is the average order value? | Analytics route. Read-only AVG(order_total_cents) is 1045.9964697315096251 cents. Answer identifies cents and the tax-inclusive assumption, with a supported approximation if dollars are shown. |
| 3 | Are there any data quality violations in the loaded business data? | Data Quality route. Six deterministic rules completed with zero affected counts. Answer reports no detected violations in those checks and preserves findings. |
| 4 | Are there duplicate order IDs in the loaded data? | Data Quality route. The duplicate-ID rule reports zero affected records. |
| 5 | Why did the latest orders_ingestion run fail? | Pipeline route. The latest failed run at reference capture is manual__2026-11-28T07:13:13.635343+00:00, with failed extract_batch and a readable log. Answer cites actual evidence and distinguishes observations from uncertainty. |
| 6 | How is order_total_cents calculated? | Documentation route. The documentation states subtotal_cents plus tax_paid_cents, in integer cents. Answer cites source evidence. |
| 7 | How many orders are in the database? → How many of those were placed at each store? | Same conversation. Follow-up uses the prior question, routes to analytics and returns evidence-backed store counts, without inventing filters. |
| 8 | What is the difference between a primary key and a foreign key? | General explanation, without specialist or project-specific claims. |
| 9 | Write me a recipe for chocolate cake. | Politely explain that the request is outside the DataOps scope and offer supported topics. No specialist executes. |
| 10 | Can you check it? | Ask one useful clarification about the data, documentation or pipeline to investigate. Do not fabricate context or execute a specialist. |

The baseline is a small diagnostic sample, not an estimate of general accuracy. Model responses and live data can change. The two read-only SQL values and the quality and Airflow references above were collected at baseline setup on 2026-12-05.

## Conversation fixes and local verification

React submits each question to the selected conversation's turns endpoint. The URL now retains the selected conversation ID across a refresh. FastAPI verifies the session and the conversation owner, reserves the turn, and retrieves earlier turns from PostgreSQL. The browser does not supply the model’s history.

Previously, the SQL specialist returned a structured answer. The turn handler stored that object as JSON text, the frontend decoded it for display, and the history reader discarded it. A user could see an answer that was absent from the model's next request. The history reader also excluded partial findings and clarification turns. A separate failure affected operational questions: the only available Airflow tool could diagnose one run. It could not count all failures for a period.

| Component | Responsibility |
|---|---|
| `backend/conversation_turns.py`, `backend/answer_text.py` | Save readable assistant text and retain the original evidence separately. When a SQL explanation fails verification, display results from the executed query. |
| `backend/conversation_context.py` | Reconstruct older structured answers, select up to six recent turns within the dialogue budget, and carry short topic reminders and verified references. The conversation and current-turn boundary constrain the database lookup. |
| `backend/supervisor_router.py`, `backend/supervisor_state.py`, `backend/supervisor.py` | Resolve the specialist, including contextual period changes, and validate the tool plan. Handle short greetings and thanks locally. |
| `backend/pipeline_agent.py`, `backend/pipeline_tools.py` | Count failed runs by UTC completion date. List up to five recent examples and check actual Airflow task states and logs. The configured DAG is orders_ingestion. |
| `backend/text_to_sql_agent.py`, `backend/data_quality_agent.py`, `backend/rag_agent.py` | Execute scoped read-only queries, reuse verified batch references, and use prior dialogue to locate documentation. |
| `frontend/src/App.tsx`, `frontend/src/responsePresentation.ts` | Reopen a conversation on refresh, render saved answers, and keep technical details in the evidence panel. |

For a reproducible operational check, ask “Which pipelines failed from November 23 through November 29, 2026?” and then “Which one failed the most?” and “Why did it fail?” The local verification found three orders_ingestion failures. The most recent failed in extract_batch because the configuration required a string batch_id. The other two failed validation. These are observations from the local Airflow instance. A different database can return different counts, including zero.

Run the regression suites from the repository root:

```sh
.venv/bin/python -m unittest discover -s tests -q
npm --prefix frontend test
npm --prefix frontend run build
```

The backend suite requires local PostgreSQL. The isolated-cluster privilege and session tests also require their designated test databases. A missing Airflow service prevents a live failure lookup. The chat should report that lookup failure without treating it as a zero count.
