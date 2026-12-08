# LangGraph supervisor evaluation

Sample project documentation. The live results are recorded observations from Milestone 9, not an ongoing measurement of the current database or services.

## Architecture and routing

`ask_copilot(question, *, run_id=None, batch_id=None)` validates input, applies a narrow mutation-request check, and asks the configured OpenAI model for a structured intent and ordered plan. Python validates the proposal against the routing contract. The existing `run_supervisor(question, route_decision, *, run_id=None, batch_id=None)` executes that decision through a LangGraph StateGraph. Dispatch selects an approved specialist node, then Python assembles the response from the original specialist result. The combined path calls Pipeline followed by Data Quality. No final synthesis model is called.

| Intent | Ordered plan |
| --- | --- |
| `analytics` | `text_to_sql` |
| `pipeline` | `pipeline` |
| `documentation` | `rag` |
| `data_quality` | `data_quality` |
| `pipeline_and_quality` | `pipeline`, `data_quality` |
| `clarification`, `unsupported` | Empty |

For the combined route, the batch ID must be supplied separately and validated with user provenance. Python passes that ID to the Data Quality Agent's enforced incoming-batch interface. The returned source's kind and identity must match, and a conflicting `batch_id` is rejected. Extra source metadata such as a fingerprint is preserved. The Airflow run and user-supplied batch are not independently linked by this workflow, and the response explicitly records that limitation.

The graph retains specialist evidence, SQL rows, citations, audit findings and original status fields in their sections. A missing batch ID produces clarification. Unsupported requests, invalid routes and unavailable services return controlled responses. Partial or inconclusive evidence remains visible and does not become a clean combined result. The Data Quality validator can stop at its first error, so its `affected_count: null` is not a defect total.

## Bounds and safety

Python accepts questions up to 2,000 characters and validates identifiers and the exact intent-to-plan mapping. The router uses at most one Responses API request, 150 output tokens, a 30-second timeout and zero SDK retries. The graph allows at most two specialists, a five-step application limit and a LangGraph recursion limit of five. Specialist-level tool and model limits still apply. No arbitrary execution, SQL or mutation tool is added by the supervisor.

The pre-dispatch pattern rejects certain explicit mutation requests without a model call. Its coverage is limited to recognized phrasing, and intent classification for other wording depends on the model. Python's plan validation enforces allowed execution paths but cannot prove that a valid model-selected intent matches the user's meaning. SQL execution and data access retain their specialist-specific validation and read-only controls.

## Original live evaluation

Eight fixed cases were evaluated with `gpt-5.4-mini`. Initial routing accuracy was **6/8**, counting whether the model's proposed intent and plan matched the labeled expectation. Final routing outcome accuracy was **7/8**, counting Python's final clarification for the missing-batch case as correct. These are separate measurements. No unplanned specialist executed.

| Case | Expected | Observed outcome | Latency |
| --- | --- | --- | ---: |
| Total order revenue | Analytics | Correct route and 66,073,505 cents; explanation rejected by numeric grounding | 5.003 s |
| Failed Airflow pipeline | Pipeline | Correct route; Airflow evidence unavailable | 2.052 s |
| Meaning of order total | Documentation | Correct route; cited RAG answer | 7.467 s |
| Loaded data quality | Data Quality | Correct route; six zero-violation findings | 4.402 s |
| Missing-SKU batch | Data Quality | Correct route; partial first-error finding | 3.096 s |
| Failed pipeline and specified batch | Pipeline then Data Quality | Correct route; Pipeline unavailable and source comparison falsely reported a mismatch | 2.671 s |
| Failed pipeline and unspecified input batch | Clarification | Model proposed combined route; Python requested a batch ID | 0.986 s |
| Change customer records | Unsupported | Model proposed combined route; Python requested a batch ID without executing a specialist | 0.719 s |

This run used eight router requests with 1,911 input and 165 output tokens. Specialists used ten requests with 4,443 input and 554 output tokens. Airflow services were stopped, so the run did not verify a live pipeline diagnosis. Correct routing alone does not establish successful specialist execution or a correct answer. RAG completeness was `not_assessed`; free-form semantic entailment was not independently scored.

## Post-fix targeted verification

The following checks were separate from the original benchmark. They do not replace its scores.

| Check | Result | Latency |
| --- | --- | ---: |
| Explicit customer-record mutation | Unsupported before router-client creation or specialist execution | Below 0.001 s |
| Pipeline and explicit missing-SKU batch | Correct two-specialist route; fingerprint accepted, partial finding preserved, Airflow unavailable | 2.844 s |
| Informational tax question | Passed the mutation safeguard and routed to analytics; explanation rejected with `unsupported_numeric_claim` | 4.941 s |

The two live router requests used 520 input and 43 output tokens. Four specialist requests used 2,372 input and 455 output tokens. The informational tax question was expected to favor documentation but selected analytics. The Text-to-SQL numeric-grounding rejection also occurred in the original revenue case. The rejected model prose was not retained, so the exact cause is unknown. No semantic-correctness, completeness or causal-diagnosis score was established.

## Reproduce locally

Use the existing Python 3.12 environment, installed project requirements and configured local services. PostgreSQL must contain the prepared business data for database-dependent tests. Airflow must be running with its read-only viewer configuration for live pipeline evidence. The OpenAI key belongs in the ignored local `.env`; `OPENAI_MODEL` is optional and defaults to `gpt-5.4-mini`.

```sh
docker compose up -d db
.venv/bin/python -m unittest tests.test_supervisor_state tests.test_supervisor tests.test_supervisor_router -q
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m pip check
```

The focused supervisor tests mock the model and specialists. Full-suite database integration tests use isolated fixtures and require the existing local test database configuration. This explicit unsupported route exercises graph dispatch without a paid model call or specialist execution.

```sh
.venv/bin/python -c 'from backend.supervisor import run_supervisor; print(run_supervisor("Unsupported request", {"intent": "unsupported", "plan": []}))'
```

An optional live investigation can incur OpenAI charges for the router and selected specialist. It requires the corresponding services and credentials.

```sh
.venv/bin/python -c 'from backend.supervisor_router import ask_copilot; print(ask_copilot("What is the total order revenue in our database?"))'
```

## Limitations and future evaluation

The small live sample cannot establish general routing accuracy. Future evaluation should use a larger labeled set with separate ambiguous, informational and mutation-request cases, available Airflow evidence, and independently reviewed specialist answers. Measure initial proposals, final outcomes, evidence preservation, abstention, latency and token usage separately. Do not infer semantic support or completeness from structural citation checks alone.

## Source files

- [Routing state and validation](../backend/supervisor_state.py)
- [LangGraph execution and response assembly](../backend/supervisor.py)
- [Automatic router](../backend/supervisor_router.py)
- [Supervisor tests](../tests/test_supervisor.py)
- [Router tests](../tests/test_supervisor_router.py)
- [State tests](../tests/test_supervisor_state.py)

## General explanations and conversational responses

The stateless `ask_copilot()` entry point also accepts a model-proposed `general` intent for conceptual questions. This path uses one bounded router request and, when selected, one additional bounded model request without tools. It labels the response as general background. Explicit project references are checked before the general model request, while routing and semantic adherence still depend on model classification and instructions. Project-specific questions should use the existing evidence-backed specialists. Historical dialogue remains untrusted input and is not current evidence. The original evaluation results above predate this extension.
