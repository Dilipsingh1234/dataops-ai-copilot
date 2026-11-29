# Troubleshooting

Sample project documentation.

## Find a failed ingestion task

Open the local Airflow UI, select `orders_ingestion`, select the relevant run, and inspect task states and the failed task's log. Record the DAG ID, run ID, task ID, attempt and batch ID. `upstream_failed` means a dependency prevented that task from running, so inspect the earlier failed task. Task logs can contain data values and should be handled carefully.

The existing Pipeline Troubleshooting Agent can retrieve Airflow evidence through its read-only client. Its explanations depend on available logs and may report incomplete evidence. The Text-to-SQL agent uses a separate restricted executor for business-data questions. Neither agent is a documentation retrieval agent.

## Check extraction failures

Confirm that the requested batch ID matches its directory and manifest. Check that the manifest and both expected CSVs are present and that checksums match. Extraction validates manifest metadata and file bytes, while header and row checks occur later. Treat checksum failures as a reason to investigate the batch's source and integrity.

## Check validation failures

For `expected nonnegative integer cents`, inspect the named row and monetary column for non-digits or an out-of-range value. For `missing column sku`, compare the item header with the required header. For unknown IDs, check the source reference data and the referenced value. For amount mismatches, inspect item prices, the store tax rate and rounding. Do not put credentials in logs or issue reports.

Create a corrected batch through the appropriate controlled process with a new batch ID, then validate it before requesting another run. The generator rejects replacement contents for an existing published batch, and the loader rejects a changed fingerprint for a committed ID.

## Check load and availability failures

An `already_loaded` result means the ledger already contains the same batch fingerprint and counts. A conflict indicates that the committed batch ID does not match the submitted fingerprint or counts. Existing order or item IDs are also rejected for a new batch. Inspect the ledger and task logs using an appropriately authorized operator account before deciding how to proceed.

For a PostgreSQL availability error, check the database service and network connectivity without printing connection strings or passwords. Airflow retries the classified transient failures once after 30 seconds. A load transaction rolls back its ledger claim and inserts on failure.

## Check local notifications

Mailpit captures local failure mail. A task failure email contains a fixed summary and identifiers, while detailed diagnosis belongs in the task log. If mail is missing, inspect the callback execution in DAG processor logs and check Mailpit service availability. The callback records a generic message if sending fails, so an email is not guaranteed.

## Verified against source files

- [Airflow DAG](../dags/orders_ingestion.py)
- [Batch validator](../scripts/validate_batch.py)
- [Batch loader](../scripts/load_batch.py)
- [Failure notification callback](../scripts/failure_notification.py)
- [Pipeline evidence tool](../backend/pipeline_tools.py)
- [Pipeline agent](../backend/pipeline_agent.py)
- [Text-to-SQL agent](../backend/text_to_sql_agent.py)
- [Compose services](../compose.yaml)
