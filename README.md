# DataOps AI Copilot

DataOps AI Copilot is a local conversational assistant for exploring sample business data and investigating data pipeline issues. It combines a React chat interface, a Python API, PostgreSQL, and a real Apache Airflow ingestion workflow.

The project addresses a common data engineering problem: useful information is spread across business tables, documentation, data checks, and pipeline logs. Users can ask questions in plain language and the Copilot routes them to the relevant source. The sample business is fictional; do not connect this prototype to company systems or use it as a public production service.

## Key features

- **Ask questions about business data.** The SQL specialist translates a question into a PostgreSQL read query, validates it, executes it with restricted database access, and explains returned results.
- **Find project guidance.** The documentation specialist searches the project’s schema, metrics, validation, ingestion, and troubleshooting documents. Answers include source names and headings.
- **Check data quality.** Deterministic checks report measured issues in loaded data or a selected incoming batch, including missing values, duplicates, invalid references, and batch validation findings.
- **Investigate Airflow failures.** The pipeline specialist reads actual `orders_ingestion` runs, task states, and logs through the Airflow API. It reports observed log evidence and qualified explanations.
- **Keep conversation context.** Conversations and messages can be saved in PostgreSQL, and follow-up questions can use prior turns.
- **Notify on task failure.** Airflow’s task failure callback sends a short notification to the local Mailpit SMTP service in the supplied Compose setup.

The assistant does not repair or rerun failed jobs. The Airflow DAG is manually triggered (`schedule=None`), and automatic email delivery outside the local Mailpit setup requires configuring an appropriate SMTP service in the code/deployment configuration.

## Dataset and synthetic data

The historical sample is the fictional Jaffle Shop dataset from dbt Labs: five CSV files for customers, stores, products, orders, and order items. The files are intentionally not included in this repository checkout. Download the pinned snapshot and verify it using the instructions in [`data/jaffle_shop/PROVENANCE.md`](data/jaffle_shop/PROVENANCE.md) and [`SHA256SUMS`](data/jaffle_shop/SHA256SUMS). That provenance document notes that redistribution terms for the upstream files are unclear.

The project can create additional deterministic synthetic order batches from those reference files. A seed and batch ID make generated IDs and contents repeatable. Each batch contains order and item CSVs plus a manifest with counts and checksums. Airflow validates the batch against its manifest, CSV rules, and database reference data before loading it. The synthetic input directory is local and ignored by Git.

Generate a batch after fetching and loading the historical sample:

```sh
.venv/bin/python -m scripts.generate_orders \
  --batch-id demo-20261217 \
  --business-date 2017-09-01 \
  --seed 42 \
  --orders 10
```

## Architecture and workflow

```mermaid
flowchart TD
    Data["Pinned Jaffle CSVs + generated batch"] --> Airflow["Apache Airflow: orders_ingestion"]
    Airflow --> DB[("PostgreSQL + pgvector")]
    Airflow -. "task failure callback" .-> Mailpit["Mailpit email capture"]
    Browser["React + TypeScript chat"] <--> API["FastAPI"]
    API --> Supervisor["LangGraph supervisor"]
    Supervisor --> SQL["SQL specialist"]
    Supervisor --> RAG["Documentation specialist"]
    Supervisor --> Quality["Data quality specialist"]
    Supervisor --> Pipeline["Pipeline specialist"]
    SQL --> DB
    RAG --> DB
    Quality --> DB
    Pipeline --> AFAPI["Airflow read API: runs, tasks, logs"]
    AFAPI --> Airflow
```

The batch workflow runs three Airflow tasks in order: `extract_batch`, `validate_batch`, and `load_batch`. A failed task produces real Airflow state and logs; its failure callback attempts to send a notification to Mailpit. Separately, a user can ask the chat to investigate a failure, and the pipeline specialist reads evidence from the Airflow API. The LangGraph supervisor selects one specialist or, for supported combined questions, runs pipeline and quality investigations in sequence.

## Technology stack

| Area | Tools | Purpose |
| --- | --- | --- |
| Web interface | React 19, TypeScript, Vite, CSS | Chat, sign-in, and saved conversations |
| API and orchestration | Python, FastAPI, Pydantic, LangGraph, OpenAI API | Request validation, routing, and model-backed responses |
| Data store | PostgreSQL 17, pgvector, SQLAlchemy, Psycopg | Sample data, conversations, and documentation vectors |
| SQL safety | SQLGlot and restricted PostgreSQL roles | Validate read queries and limit database privileges |
| Retrieval | sentence-transformers and pgvector, with a BM25 fallback for a stale/unavailable index | Find relevant project documentation |
| ETL and notifications | Apache Airflow 3.4.0, Docker Compose, Mailpit | Run batch ingestion, retain task logs, and capture local failure mail |
| Checks | pytest and Vitest | Backend and frontend tests |

The frontend uses local CSS; Tailwind is not part of the current package setup.

## Repository structure

```text
backend/       FastAPI routes, supervisor, specialists, database and safety tools
dags/          Airflow DAG for synthetic order ingestion
data/          Dataset provenance and checksum manifest; raw/generated inputs are local
docs/          Schema, business rules, troubleshooting, and evaluation notes
frontend/      React + TypeScript chat application
migrations/    PostgreSQL schema changes
scripts/       Dataset loaders, batch generator, indexing, and restricted-role setup
tests/         Python backend and tool tests
compose.yaml   PostgreSQL, Airflow, and Mailpit services
requirements.txt
```

## Installation and configuration

### Prerequisites

- Docker with the Docker Compose plugin
- Python 3.12 (used by the Airflow image and documented local setup)
- Node.js and npm
- Access to an OpenAI API key for model-backed chat responses

### Configure local services

1. Create a virtual environment and install the Python packages:

   ```sh
   python3.12 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env`. Replace the placeholder database and Airflow secrets with strong local values, set `OPENAI_API_KEY`, and set `LOCAL_LOGIN_SECRET` to a long random value. Keep `.env` private; it is ignored by Git. `OPENAI_MODEL` defaults to `gpt-5.4-mini` and can be changed in `.env`.

3. Create the local Airflow password file `.env.airflow_auth` as a JSON object mapping usernames to passwords, for example `{"admin":"<local-admin-password>","pipeline_viewer":"<local-viewer-password>"}`. The Compose configuration assigns `pipeline_viewer` the `viewer` role. Keep this file private and use the viewer password for `AIRFLOW_API_PASSWORD` in `.env`.

4. Start PostgreSQL and fetch the pinned CSVs by following [`PROVENANCE.md`](data/jaffle_shop/PROVENANCE.md). Then create the business schema and load the snapshot:

   ```sh
   docker compose up -d db
   docker compose exec -T db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < migrations/001_create_jaffle_shop.sql
   docker compose exec -T db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < migrations/002_create_ingestion_batches.sql
   .venv/bin/python -m scripts.load_jaffle
   ```

5. Provision the restricted database roles and documentation index. The scripts use the administrative database connection in `.env`; run each setup script only when its role has not already been created. Apply the documentation migration after the SQL reader is created and before setting up the RAG reader:

   ```sh
   .venv/bin/python -m scripts.setup_text_to_sql_reader
   ```

   Apply `migrations/003_create_documentation_chunks.sql`, then run:

   ```sh
   .venv/bin/python -m scripts.setup_rag_reader
   .venv/bin/python -m scripts.index_documents
   .venv/bin/python -m scripts.setup_data_quality_reader
   ```

   Migration 003 expects the SQL reader role to exist and should only be applied to a fresh documentation schema. Saved conversations additionally need `migrations/004_create_conversations.sql` and the `conversation_app` and `conversation_session_app` PostgreSQL roles, with the passwords named in `.env.example`; those roles must be provisioned with the restricted grants expected by the backend. There is no conversation-role setup script in this repository.

6. For the pipeline workflow, set the Airflow secrets in `.env`, configure `.env.airflow_auth`, and start the Airflow profile and local email capture:

   ```sh
   docker compose --profile airflow up -d
   ```

   The Airflow web/API is at `http://127.0.0.1:8080`; Mailpit’s inbox is at `http://127.0.0.1:8025`. The supplied notification code sends to Mailpit on the Compose network.

Some database role provisioning and migration steps require a controlled local administrator connection. Review the individual setup scripts and migration notes before applying them to an existing database.

## Run and use the application

Start the backend from the repository root:

```sh
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

In a second terminal, start the frontend:

```sh
cd frontend
npm install
npm run dev
```

Open <http://127.0.0.1:5173>. Sign in with `LOCAL_LOGIN_SECRET` from `.env`. The frontend proxies API requests to the local backend. Check `http://127.0.0.1:8000/health` for API health and `/health/db` for database connectivity.

To run ingestion, generate a batch as described above, open the Airflow UI, and manually trigger `orders_ingestion` with DAG run configuration such as:

```json
{"batch_id": "demo-20261217"}
```

The API and frontend must be started separately from Docker Compose. This is a local development prototype; its local login and CORS settings are not a deployment security boundary.

## Example questions

- “How many orders are in the dataset?”
- “What was the total order revenue?”
- “What does `customer_id` represent?”
- “Are there invalid customer IDs in the latest orders batch?”
- “Why did `orders_ingestion` fail?”
- “What did the Airflow logs show for run `<run_id>`?”
- “Summarize the pipeline failures from September 1 through September 3, 2017.”
- “Which stores had the most orders?”

Answers depend on the data and services currently loaded. The project includes evaluation scripts and notes, but those do not guarantee every natural-language question will be interpreted correctly.

## Further documentation

- [Schema dictionary](docs/schema_dictionary.md)
- [Business metrics](docs/business_metrics.md)
- [Batch validation rules](docs/data_validation.md)
- [Ingestion workflow](docs/ingestion_pipeline.md)
- [Troubleshooting guide](docs/troubleshooting.md)
- [Dataset source and fetch instructions](data/jaffle_shop/PROVENANCE.md)
