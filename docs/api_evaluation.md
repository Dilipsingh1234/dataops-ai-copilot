# FastAPI evaluation

Sample project documentation. The live observation below describes one local run; it is not a general accuracy or security measurement.

## Local deployment

Start one worker on loopback from the project root:

```sh
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

The local prototype is not approved for unauthenticated public deployment. CORS is not authentication. Public deployment requires authentication, authorization, TLS, shared rate and concurrency controls, and deployment-specific review. Keep credentials in ignored local configuration. `API_ALLOWED_ORIGINS` optionally supplies a comma-separated list of explicit origins. Defaults are `http://localhost:5173` and `http://127.0.0.1:5173`. `API_RESPONSE_WAIT_SECONDS` optionally sets the response-wait deadline in seconds, greater than zero and at most 3,600. Its default is 120.

## HTTP contract

`GET /health` reports process health without querying dependencies. `GET /health/db` runs the existing database check and returns 503 when unavailable. `POST /api/copilot/query` requires a JSON object containing `api_version` set to `"1"` and a nonblank `question` of at most 2,000 characters. Optional `run_id` and `batch_id` are separately validated using the supervisor's conventions. The API does not extract identifiers from the question. Unknown fields are rejected.

Illustrative request:

```json
{"api_version":"1","question":"Are there data quality violations?","run_id":null,"batch_id":null}
```

Illustrative response, with a shortened fictional result for readability:

```json
{"api_version":"1","request_id":"example-id","status":"partial","selected_intent":null,"executed_specialists":[],"result":{"status":"partial"},"errors":[],"limitations":[],"model_usage":null}
```

The actual `result` contains the full supervisor response and original specialist evidence. Its status is retained in the outer envelope. Selected intent and executed-specialist metadata remain null or empty because the supervisor does not consistently provide reliable structured values. Reported router usage is included when available. Each accepted request gets a server-generated request ID. Well-formed domain outcomes use HTTP 200, including partial, unsupported and unavailable outcomes.

| HTTP status | Meaning |
| --- | --- |
| 413 | Received body exceeds 16 KiB. |
| 422 | JSON or request validation failed. |
| 429 | The process's investigation slot is occupied. |
| 500 | An API-layer operation failed, or the result was malformed, non-JSON or larger than 256 KiB. |
| 504 | The HTTP response wait elapsed. |

The 429, 500 and 504 responses contain a generic detail and request ID. Validation and body-size errors contain generic details. Evidence is not silently truncated to fit the response limit. OpenAPI remains disabled.

## Worker ownership and limits

One nonblocking admission slot and one shared single-thread executor are used per API process. Extra investigations receive 429 without waiting in a supervisor queue. The submitted future releases the slot when it completes or is cancelled before it can run. A 504 or client disconnect does not stop a running synchronous worker. It retains the slot until completion. Multiple API processes each have their own slot, so a multi-process deployment needs shared coordination. A process restart can be needed for a stuck worker.

## Recorded live smoke test

One real HTTP investigation asked whether loaded business data had quality violations. It returned HTTP 200, domain status `ok`, in **4.787 seconds**. The nested supervisor result identified Data Quality. All six deterministic quality rules matched the independently measured baseline with zero affected counts and `no_issues_found`. The result retained evidence references and `completeness: not_assessed`. Outer `selected_intent` was null and `executed_specialists` was empty. The initial router proposal was not independently observed.

The router used one request with 257 input and 20 output tokens. The specialist used two requests with 582 input and 57 output tokens. Equality with this six-rule baseline does not establish general model accuracy or audit completeness.

Both health endpoints passed. Malformed JSON, a missing question and an unsupported version returned sanitized 422 responses. An oversized body returned 413. An untrusted Origin received no CORS allow-origin header. Business, ledger and RAG-index fingerprints matched before and after. The temporary Uvicorn process stopped and port 8000 had no listener. The full live response was not scanned for secrets, and its original bytes were not retained for a later full scan.

## Security verification and limitations

Mocked HTTP tests check complete error response bodies for dummy values, including malformed input, exceptions, busy admission and deadlines. They also check invalid JSON result types, oversized responses, CORS and evidence preservation. A successful supervisor result is preserved, and the API does not independently identify every arbitrary secret a user may include in legitimate result data.

The full test suite has repeatedly emitted a Psycopg open-connection `ResourceWarning`. Its root cause has not been established. Investigate it separately before asserting that all connection cleanup is verified.

## No-cost checks

The mocked tests make no paid model calls. Database-dependent regression tests require the existing local test database configuration.

```sh
.venv/bin/python -m unittest tests.test_api -q
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m pip check
```

With the local server running, these health checks do not invoke the supervisor:

```sh
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/health/db
```

## Source files

- [FastAPI application](../backend/main.py)
- [API settings](../backend/api_config.py)
- [API models](../backend/api_models.py)
- [API tests](../tests/test_api.py)
- [Supervisor evaluation](supervisor_evaluation.md)
