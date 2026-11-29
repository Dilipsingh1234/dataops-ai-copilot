# Data Quality Agent evaluation

Sample project documentation. Results below are recorded local observations from Milestone 8. Counts describe the audited snapshot and can change as data changes.

## Architecture and evidence

The deterministic rule catalog defines version `1` rules for loaded business data, committed batch ledger comparisons and incoming synthetic validation. The PostgreSQL audit runs fixed queries using `data_quality_reader` in a repeatable-read, read-only transaction with a five-second statement timeout. It counts matching violations and returns at most five deterministically ordered examples. The incoming-batch inspector snapshots bounded files and reuses the existing validator with the same restricted reader.

The agent's public entry point is `investigate_quality(question)`. Its two allowed tool choices are `audit_loaded_data` for a loaded-data or committed-ledger scope, and `inspect_quality_batch` for one incoming batch ID. Python executes the selected deterministic tool and owns its findings and evidence summaries. The model selects evidence IDs. It cannot issue arbitrary SQL, load a batch, rerun Airflow or repair records through these tools.

The response separates `audit_status`, `overall_assessment`, executed rules, deterministic findings, Python-built explanation, evidence references and limitations. `completeness` is `not_assessed`. A model-selected summary is a controlled presentation of the findings, not an independently verified free-form explanation.

## Deterministic loaded-data results

The recorded local audit completed with `no_issues_found` for these six rules. Each returned a measured affected count of zero.

| Rule | Audited population |
| --- | --- |
| `loaded.required_values` | Required columns across customers, stores, products, orders and order items. |
| `loaded.duplicate_ids` | Primary identifiers across the five business tables. |
| `loaded.foreign_keys` | Order customer and store references, and item order and product references. |
| `loaded.nonnegative_amounts` | Product prices and order subtotal, tax and total. |
| `loaded.order_arithmetic` | Order total compared with subtotal plus tax. |
| `loaded.store_tax_rate` | Store tax rates compared with the inclusive 0–1 range. |

Primary keys, foreign keys, NOT NULL and CHECK constraints already enforce many of these conditions during normal writes. The audit independently measured the stored snapshot for the listed rules. Its zero counts do not establish that every possible quality issue is absent. Current loaded-data violation examples identify the table and record, but their observed and expected descriptions are generic.

Historical orders without items are permitted. The synthetic batch's one-to-three-item rule is not applied to historical orders. Order items do not record historical sale prices, so current product prices cannot reconstruct historical item-level sales.

## Batch results

| Committed ledger batch | Orders actual / expected | Items actual / expected | Result |
| --- | ---: | ---: | --- |
| `synthetic-20170901-001` | 10 / 10 | 20 / 20 | pass |
| `synthetic-20170902-001` | 10 / 10 | 20 / 20 | pass |

The ledger audit counts orders by `source_batch_id` and counts items through their parent orders. An unknown ledger ID yields `not_applicable` and an inconclusive overall assessment. A verified batch with no matching rows is a measured count, rather than an unknown ID.

| Incoming batch | Recorded result | Evidence |
| --- | --- | --- |
| `synthetic-20170901-001` | complete, no issues found | `synthetic.validator` passed. |
| `failure-subtotal-20170903` | partial, issues found | `raw_orders.csv` row 2, `subtotal` expected nonnegative integer cents. |
| `failure-sku-20170903` | partial, issues found | `raw_items.csv` row 1, required `sku` column missing. |
| `quality-missing-test-001` | error, inconclusive | Batch directory or required files unavailable. |

The validator stops at the first error. Its failing finding has `affected_count: null` and states that remaining checks were not assessed. It does not provide a complete defect inventory. A skipped or unavailable check is different from a measured zero. An empty applicable population can yield `not_applicable`.

## Recorded live agent verification

The following five investigations were run in Step 8E-1 with `gpt-5.4-mini`. All selected the intended tool and their returned deterministic findings matched independently obtained baselines.

| Investigation | Agent result | Audit status / assessment | Latency |
| --- | --- | --- | ---: |
| Loaded business data | `ok` | complete / no issues found | 3.631 s |
| Committed `synthetic-20170901-001` | `ok` | complete / no issues found | 2.169 s |
| Incoming invalid subtotal | `ok` | partial / issues found | 2.183 s |
| Incoming missing SKU | `ok` | partial / issues found | 2.631 s |
| Incoming nonexistent batch | `unavailable` | error / inconclusive | 0.921 s |

The run used nine model requests, 2,054 input tokens and 227 output tokens. All five findings matched their baseline, which is a 5/5 result for this specific comparison. It does not measure general accuracy across different data or questions. The ledger's detailed 10/10 and 20/20 comparisons appeared in deterministic findings, while the explanation summarized the rule outcome.

## Evaluation rubric

Automatically check the selected tool and scope, equality with deterministic findings, referenced rule and example IDs, preservation of partial/error status, and numeric or identifier values in Python-owned summaries. Verify that unsupported model-selected IDs and unavailable tools return safe fallback behavior.

Manually assess whether the explanation is relevant and complete for the question, whether an abstention is appropriate, and whether any proposed action is supported. Record latency and model usage separately. The five-case run supports the reported baseline comparison. It does not establish an aggregate semantic-correctness, completeness or remediation score.

## Security and limitations

`data_quality_reader` has SELECT access to the five business tables and `ingestion_batches`. The reviewed local role has no documentation-table SELECT, table writes, database or schema CREATE, TEMP, role membership or elevated role attributes. The database default is read-only. The audit explicitly starts a read-only transaction and uses fixed queries.

Batch validation has file-size bounds and database timeouts, but no hard wall-clock deadline covering the entire Python parsing and validation operation. It reads reference sets into memory. The earlier tests simulated query timeout handling; they did not independently induce a real statement timeout. The local database is constraint-heavy, and the five live cases are a small evaluation set. Future evaluation can add labelled incomplete and failure cases, latency measurements and a controlled timeout test.

## Reproduce locally

Use the existing Python 3.12 environment and local ignored `.env`. The database and its business tables, ledger, sample data and approved incoming batches must already be prepared. From the project root:

```sh
docker compose up -d db
```

On a fresh local setup, run the following once using the configured administrative setup account. Do not rerun it when `data_quality_reader` already exists. The script generates a local password if necessary and stores it in the ignored `.env`.

```sh
.venv/bin/python -m scripts.setup_data_quality_reader
```

Run deterministic tools with the restricted reader:

```sh
.venv/bin/python -c 'from backend.data_quality_tools import audit_quality; print(audit_quality("loaded_business_data"))'
.venv/bin/python -c 'from backend.data_quality_tools import audit_quality; print(audit_quality("committed_batch_ledger", batch_id="synthetic-20170901-001"))'
.venv/bin/python -c 'from backend.data_quality_batch import inspect_quality_batch; print(inspect_quality_batch("failure-sku-20170903"))'
.venv/bin/python -m unittest discover -s tests -q
```

The tests include disposable PostgreSQL databases and require the existing administrative test privileges. For an optional paid live investigation, configure the OpenAI key in ignored `.env` and run:

```sh
.venv/bin/python -c 'from backend.data_quality_agent import investigate_quality; print(investigate_quality("Are there any data quality violations in the loaded business data?"))'
```

The optional command can make up to two model requests. No paid calls were made to prepare this report.

## Source files

- [Rule catalog and findings](../backend/data_quality.py)
- [Read-only PostgreSQL audit](../backend/data_quality_tools.py)
- [Synthetic batch inspection](../backend/data_quality_batch.py)
- [Data Quality Agent](../backend/data_quality_agent.py)
- [Reader setup](../scripts/setup_data_quality_reader.py)
- [Synthetic validator](../scripts/validate_batch.py)
