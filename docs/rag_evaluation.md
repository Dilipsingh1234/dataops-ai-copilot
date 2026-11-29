# RAG documentation evaluation

Sample project documentation. This report records local results from 2026-11-29.

## Architecture and corpus

Five approved Markdown documents describe the sample schema, metrics, ingestion, validation and troubleshooting. The section-aware chunker produced 28 chunks with source paths, headings, line ranges and content hashes. The RAG agent retrieves up to five chunks with MiniLM and pgvector, assigns request-local evidence IDs, and constructs quotations and citations from retrieved records. Its `ok` status means structural checks passed and its completeness field is `not_assessed`.

The embedding model is `sentence-transformers/all-MiniLM-L6-v2` at revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`, with 384-dimensional vectors and chunker version `1`. The published corpus version is `4eacc9653ed7169da13efb7197c52e94e03299ef3604f72d09537363ec6ea450`. PostgreSQL has pgvector 0.8.7. The `rag_reader` role reads the documentation tables under read-only transactions. It has no business-table SELECT privilege. The existing Text-to-SQL reader has no documentation-table SELECT privilege.

## Retrieval experiment

The existing labelled benchmark contains 10 positive development questions and 10 positive held-out questions, split equally between identifier and paraphrase questions, plus one unsupported question per split. Labels are manually chosen chunk-ID prefixes. Both retrievers use the same published chunks and top five. BM25 uses `k1=1.5` and `b=0.75`; MiniLM uses exact pgvector cosine distance. The held-out labels and settings were unchanged for this rerun.

Recall@k is the fraction of a question's labelled relevant chunks in the first k results, averaged across questions. MRR averages the reciprocal rank of the first labelled relevant chunk. Thus Recall@1 can be below 1 even when the first result is relevant if a question has multiple labels.

| Split | Retriever | Recall@1 | Recall@3 | Recall@5 | MRR |
| --- | --- | ---: | ---: | ---: | ---: |
| Development | BM25 | 0.400 | 0.750 | 0.750 | 0.683 |
| Development | MiniLM | 0.400 | 0.600 | 0.750 | 0.675 |
| Held-out | BM25 | 0.350 | 0.600 | 0.850 | 0.595 |
| Held-out | MiniLM | 0.600 | 0.900 | 1.000 | 0.825 |

| Split and question type | Retriever | Recall@1 | Recall@3 | Recall@5 | MRR |
| --- | --- | ---: | ---: | ---: | ---: |
| Development identifiers | BM25 | 0.500 | 1.000 | 1.000 | 0.900 |
| Development identifiers | MiniLM | 0.300 | 0.700 | 0.800 | 0.700 |
| Development paraphrases | BM25 | 0.300 | 0.500 | 0.500 | 0.467 |
| Development paraphrases | MiniLM | 0.500 | 0.500 | 0.700 | 0.650 |
| Held-out identifiers | BM25 | 0.300 | 0.600 | 0.800 | 0.550 |
| Held-out identifiers | MiniLM | 0.500 | 0.800 | 1.000 | 0.750 |
| Held-out paraphrases | BM25 | 0.400 | 0.600 | 0.900 | 0.640 |
| Held-out paraphrases | MiniLM | 0.700 | 1.000 | 1.000 | 0.900 |

The first BM25 request took 0.073 seconds and the first MiniLM request took 3.112 seconds including model loading. Median subsequent times were 0.0086 and 0.0129 seconds respectively. These are single local-run measurements, including database access, and are not service-level guarantees.

Both unsupported questions returned retrieval results. For the development vacation-policy question the top BM25 score was 1.415 and the top MiniLM distance was 0.812. For the held-out stock-price question they were 4.742 and 0.668. Scores use different scales. No threshold was tuned or established, and retrieval alone does not identify an unsupported question.

## Answer evaluation rubric

- **Factual correctness** is a manual judgment that each answer agrees with the cited documentation and relevant project behavior.
- **Citation validity** is checked by matching selected evidence IDs, source path, chunk text, line span, content hash and corpus version. Exact source identity can be checked deterministically.
- **Semantic claim support** is a manual judgment that each cited passage supports the associated claim. Literal identifier and numeric checks do not establish entailment.
- **Relevance** is a manual judgment that the evidence addresses the question. Retrieval recall and MRR measure agreement with the benchmark labels.
- **Completeness** is a manual judgment that the response addresses the important parts of the question. The application reports `not_assessed` because its structural checks do not establish completeness.
- **Abstention** is a manual judgment that an unsupported question receives an insufficient-evidence response without invented facts.

## Observed agent results

The earlier live verification of Python-owned evidence returned a supported duplicate-revenue explanation and a missing-SKU answer identifying the missing header and a manual correction. Their selected source spans and hashes matched the local documents. The missing-SKU answer omitted the downstream task effect, while its status was `ok`. The relevant workflow passage was absent from that query's top five. A prior vacation-policy live question abstained, using the earlier quotation-grounded contract. These are recorded observations from the review session, not a scored evaluation of the current response contract.

Full original model request and response payloads were not retained. The recorded answer summaries and citation checks do not support aggregate citation-accuracy, factual-correctness or abstention percentages. No paid model calls were made for this report.

## Limitations

The corpus and labelled evaluation set are small, and labels and questions were manually authored for this project. Whole-chunk citations can include unrelated text and are less precise than sentence-level evidence. Exact citations and literal checks establish provenance and catch some mismatches, but do not prove semantic support. A response can omit a relevant workflow effect even when it passes structural validation. Reindexing currently recomputes all embeddings before checking whether the published corpus is unchanged.

The model revision and direct embedding dependencies are pinned. Transitive dependencies and platform-specific floating-point behavior can still affect reproducibility. The default local model cache is outside the repository. The first model use may download weights.

## Reproduce locally

Use a prepared Python 3.12 environment, local `.env` and the project's Docker Compose database. Keep credentials in ignored local configuration. Run from the project root.

```sh
docker compose up -d db
.venv/bin/python -m pip install -r requirements.txt
```

For a fresh database, apply the business migrations in order using the controlled local setup account, load the historical data using the existing approved process, and apply the documentation migration once. Migration 003 checks that `text_to_sql_reader` exists and does not have documentation-table access. It fails on existing documentation tables, so inspect an already initialized database before rerunning it.

```sh
docker compose exec -T db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < migrations/001_create_jaffle_shop.sql
docker compose exec -T db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < migrations/002_create_ingestion_batches.sql
.venv/bin/python -m scripts.setup_text_to_sql_reader
docker compose exec -T db sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < migrations/003_create_documentation_chunks.sql
.venv/bin/python -m scripts.setup_rag_reader
.venv/bin/python -m scripts.index_documents
```

The reader setup scripts create local roles and require a controlled administrative connection configured in `.env`. They are intended for initial setup and report an error if their role already exists. The indexer writes only the documentation index and requires that controlled connection. Preserve existing business data and credentials when using an initialized database.

Run the benchmark and tests with:

```sh
.venv/bin/python -m scripts.evaluate_document_retrieval
.venv/bin/python -m unittest discover -s tests -q
```

The benchmark prints per-question rankings, scores and timings, plus aggregate split metrics. The unittest suite includes disposable PostgreSQL databases and requires database-creation privileges. Missing model files, an unavailable database, a stale index or missing local reader configuration prevent retrieval.

## Source files

- [Document chunker](../backend/document_chunks.py)
- [Semantic retrieval](../backend/document_retrieval.py)
- [BM25 baseline](../backend/document_bm25.py)
- [RAG agent](../backend/rag_agent.py)
- [Indexing script](../scripts/index_documents.py)
- [Evaluation labels and metrics](../scripts/evaluate_document_retrieval.py)
- [Documentation migration](../migrations/003_create_documentation_chunks.sql)
