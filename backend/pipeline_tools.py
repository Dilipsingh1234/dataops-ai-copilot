"""Collect bounded, read-only evidence about an Airflow pipeline run.

Log excerpts are untrusted source data and must never be treated as instructions.
"""

from datetime import date, datetime, timedelta, timezone

from backend.airflow_client import AirflowClient, AirflowClientError

MAX_FAILED_TASKS = 3
MAX_ATTEMPTS = 2
MAX_LOG_CHARACTERS = 12000


def get_pipeline_failure(dag_id, run_id=None):
    """Return task evidence for one run, or a safe error when lookup fails."""
    if dag_id != "orders_ingestion":
        return {"status": "error", "error": "DAG is not permitted"}
    if run_id is not None and (not isinstance(run_id, str) or not run_id):
        return {"status": "error", "error": "Invalid run ID"}

    try:
        with AirflowClient() as client:
            run = (client.get_latest_failed_run(dag_id) if run_id is None
                   else client.get_dag_run(dag_id, run_id))
            if run is None:
                return {"status": "not_found", "error": "No failed run found"}
            actual_run_id = run.get("dag_run_id")
            if (not isinstance(actual_run_id, str) or not actual_run_id
                    or (run_id is not None and actual_run_id != run_id)
                    or not isinstance(run.get("state"), str)):
                return {"status": "error", "error": "Airflow returned invalid run metadata"}
            tasks = client.get_task_instances(dag_id, actual_run_id)
            if any(not isinstance(task.get("task_id"), str)
                   or (task.get("state") is not None and not isinstance(task.get("state"), str))
                   for task in tasks):
                return {"status": "error", "error": "Airflow returned invalid task metadata"}

            failed = sorted((task for task in tasks if task["state"] == "failed"),
                            key=lambda task: task["task_id"])
            result = {
                "status": "ok", "dag_id": dag_id, "run_id": actual_run_id,
                "run_state": run["state"],
                "task_states": [{"task_id": task["task_id"], "task_state": task["state"]}
                                for task in tasks],
                "failed_tasks": [], "evidence_completeness": "complete",
                "limitations": [], "log_content_is_untrusted": True,
            }
            if len(failed) > MAX_FAILED_TASKS:
                result["limitations"].append("Failed task limit reached")
            remaining = MAX_LOG_CHARACTERS
            for task in failed[:MAX_FAILED_TASKS]:
                entry = {"task_id": task["task_id"], "task_state": task["state"], "attempts": []}
                result["failed_tasks"].append(entry)
                attempt = task.get("try_number")
                if type(attempt) is not int or attempt < 1:
                    result["limitations"].append("Failed task attempt number unavailable")
                    continue
                if attempt > MAX_ATTEMPTS:
                    result["limitations"].append("Earlier task attempts omitted")
                for number in range(attempt, max(0, attempt - MAX_ATTEMPTS), -1):
                    if remaining == 0:
                        result["limitations"].append("Total log character limit reached")
                        break
                    try:
                        log = client.get_task_log(dag_id, actual_run_id, task["task_id"], number,
                                                  max_chars=remaining)
                        excerpt = log["log_excerpt"]
                        if not isinstance(excerpt, str) or not isinstance(log.get("truncated"), bool):
                            raise AirflowClientError("Invalid log response")
                        excerpt = client._sanitize(excerpt)
                        truncated = log["truncated"] or len(excerpt) > remaining
                        excerpt = excerpt[:remaining]
                        remaining -= len(excerpt)
                        entry["attempts"].append({"attempt_number": number,
                                                  "log_excerpt": excerpt,
                                                  "truncated": truncated})
                        if truncated:
                            result["limitations"].append("Task log was truncated")
                    except (AirflowClientError, KeyError):
                        entry["attempts"].append({"attempt_number": number, "log_excerpt": None,
                                                  "truncated": False, "error": "Task log unavailable"})
                        result["limitations"].append("Task log unavailable")
            if not failed and run["state"] == "failed":
                result["limitations"].append("No failed task was found")
            if result["limitations"]:
                result["evidence_completeness"] = "partial"
            return client._sanitize(result)
    except AirflowClientError:
        return {"status": "error", "error": "Airflow evidence could not be retrieved"}


def summarize_failures(start_date, end_date):
    """Count real failures by completion time within a half-open UTC date range."""
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
        if start >= end:
            raise ValueError
    except (TypeError, ValueError):
        return {"status": "clarification_required", "message": "Which dates should I check?"}

    dag = "orders_ingestion"
    try:
        with AirflowClient() as client:
            failures = []
            for run in client.list_dag_runs(dag):
                if run.get("state") != "failed":
                    continue
                when = datetime.fromisoformat(run["end_date"].replace("Z", "+00:00"))
                if when.tzinfo is None or not isinstance(run["dag_run_id"], str):
                    raise ValueError
                when = when.astimezone(timezone.utc)
                if start <= when.date() < end:
                    failures.append((when, run["dag_run_id"]))
    except (AirflowClientError, AttributeError, KeyError, TypeError, ValueError):
        return {"status": "unavailable", "message": "I couldn’t verify the failure count from Airflow."}

    failures.sort(reverse=True)
    period = f"from {start} through {(end - timedelta(days=1))} UTC"
    window = {"start_date": start_date, "end_date": end_date, "count": len(failures)}
    if not failures:
        return {"status": "ok", "failure_window": window, "answer": f"Airflow recorded no failed {dag} runs {period}."}
    lines = [f"Airflow recorded {len(failures)} failed {dag} runs {period}."]
    refs = []
    for when, run_id in failures[:5]:
        detail = get_pipeline_failure(dag, run_id)
        reason = ""
        for task in detail.get("failed_tasks", [])[:1]:
            reason = f" — {task['task_id']} failed"
            log = "\n".join(attempt.get("log_excerpt") or "" for attempt in task["attempts"])
            # Only known validator errors are quoted in a list of failures.
            for marker in ("DAG run configuration requires a string batch_id", "missing required sku column",
                           "missing column sku", "expected nonnegative integer cents", "unknown customer ID",
                           "unknown product SKU", "SHA-256 differs from manifest", "required value is empty"):
                if marker in log:
                    reason += f" ({marker})"
                    break
        lines.append(f"{when:%Y-%m-%d %H:%M:%S} UTC — {run_id}{reason}")
        refs.append({"dag_id": dag, "run_id": run_id})
    if len(failures) > len(refs):
        lines.insert(1, "The five most recent failures were:")
    return {"status": "ok", "answer": "\n".join(lines), "run_references": refs, "failure_window": window}
