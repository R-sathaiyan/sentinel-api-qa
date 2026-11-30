# AI API Test Generator

A database-free OpenAPI testing workbench that combines deterministic schema-derived checks with optional Pydantic-validated OpenAI/Gemini scenario suggestions. It compiles standalone parameterized Pytest suites, can execute them only against a loopback service, triages failures, and stores each run as portable files.

> **Safety boundary:** generated execution is deliberately limited to `localhost` and loopback IPs. Remote targets are rejected. Security-oriented cases are limited to benign authentication and contract validation checks; this project does not generate SQL injection, XSS, BOLA, or other exploit payloads.

## Architecture and data flow

```mermaid
flowchart LR
    A[Swagger 2 / OpenAPI 3 JSON or YAML] --> B[Parser and normalizer]
    B --> C[Normalized Pydantic contract]
    C --> D[Deterministic boundary engine]
    C --> E[Optional OpenAI / Gemini structured output]
    D --> F[Spec-grounding validation]
    E --> F
    F --> G[Jinja2 Pytest compiler]
    G --> H{Run requested?}
    H -->|Yes, loopback only| I[Pytest child process]
    H -->|Generate only| J[Suite and artifacts]
    I --> K[JUnit telemetry and scrubber]
    K --> L[AI/mock failure triage]
    L --> M[Coverage and report generator]
    J --> M
    M --> N[runs/<run_id> artifacts]
    N --> O[Streamlit dashboard / downloads]
```

### Component responsibilities

| Component | Responsibility |
|---|---|
| `src/openapi_parser.py` | Loads YAML/JSON, normalizes Swagger 2.0 and OpenAPI 3.0/3.1, resolves local refs with cycle guards, merges schema composition, extracts operations/security, computes endpoint diffs. |
| `src/scenario_generator.py` | Builds deterministic positive, required-field, type, null/empty, enum, and exact numeric/string boundary cases; optionally asks an LLM for realistic cases; grounds output in the contract. |
| `src/models.py` | Pydantic v2 contracts for parsed operations, test scenarios/workflows, execution records, diagnoses, and reports. |
| `src/code_generator.py` + `templates/` | Compiles JSON scenarios to isolated, parameterized Pytest modules with fixtures, response checks, telemetry, safe-mode skips, and request timeouts. |
| `src/test_executor.py` | Starts a non-shell Pytest subprocess, restricts the target to loopback, and extracts scrubbed JUnit telemetry. |
| `src/failure_analyzer.py` | Produces structured, scrubbed failure explanations with an LLM or offline mock. |
| `src/report_generator.py` | Computes coverage and emits HTML, JSON, and Allure-compatible result files. |
| `src/pipeline.py` | Coordinates the end-to-end run and atomically indexes artifacts without a database. |
| `app.py` | Five workflow pages for spec review, scenarios, execution, analytics, and exports. |

## Folder structure

```text
ai-api-test-generator/
├── specs/
│   ├── ecommerce_api_v1.yaml
│   └── ecommerce_api_v2.yaml
├── generated_tests/          # Latest compiled suite for convenient local use
├── templates/
│   ├── conftest.py.j2
│   └── test_suite.py.j2
├── prompts/
│   ├── scenario_generation.txt
│   └── failure_analysis.txt
├── runs/                     # Timestamped immutable run artifacts + index.json
├── logs/
├── examples/                 # Small illustrative output samples
├── src/
│   ├── __init__.py
│   ├── config.py
│   ├── models.py
│   ├── security_guard.py
│   ├── openapi_parser.py
│   ├── scenario_generator.py
│   ├── code_generator.py
│   ├── test_executor.py
│   ├── failure_analyzer.py
│   ├── report_generator.py
│   └── pipeline.py
├── tests/
│   └── test_parser_and_generator.py
├── app.py
├── main.py
├── requirements.txt
├── .env.example
└── README.md
```

## Database-free run storage

Each run is self-contained and indexed in `runs/index.json`. Writes use a temporary sibling file followed by an atomic replace.

```text
runs/
├── index.json
└── 20261130T101500Z-a1b2c3d4/
    ├── parsed_spec.json
    ├── scenarios.json
    ├── execution_results.json
    ├── ai_analysis.json
    ├── report.json
    ├── report.html
    ├── allure-results/
    │   └── <uuid>-result.json
    └── generated_tests/
        ├── conftest.py
        └── test_<operation>.py
```

`index.json` is a list of run IDs, UTC timestamps, spec titles, scenario counts, and relative artifact directories. It contains no credentials. Runs and latest generated code are plain files and can be archived or removed by the operator.

## Setup

Requirements: Python 3.10+ and a locally running API when executing tests.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

For AI-generated additions, set `AI_PROVIDER=openai` and `OPENAI_API_KEY`, or `AI_PROVIDER=gemini` and `GEMINI_API_KEY`, in `.env`. The deterministic engine works without either key. Use `AI_MODEL` to choose a model supported by the selected SDK. API keys are read from the environment, never written into run artifacts.

## CLI

Generate and run offline using the included sample spec against a local test service:

```powershell
python main.py --spec specs\ecommerce_api_v1.yaml --base-url http://127.0.0.1:8000/api/v1 --mock-ai
```

Compile and report without making HTTP calls:

```powershell
python main.py --spec specs\ecommerce_api_v1.yaml --mock-ai --generate-only
```

Diff v2 against v1 and generate only added/changed operations (`--diff-spec` is an alias):

```powershell
python main.py --spec specs\ecommerce_api_v2.yaml --previous-spec specs\ecommerce_api_v1.yaml --mock-ai --generate-only
```

Normal execution is safe mode: POST/PUT/PATCH/DELETE scenarios are skipped. To deliberately execute mutations against your local test service, pass `--allow-mutations`. This still cannot target a remote host. A bearer token can be supplied with `--auth-token`; it is passed to the subprocess through its environment and is never persisted.
For shell-history privacy, prefer the `API_TEST_AUTH_TOKEN` environment variable or an ignored `.env` file.

## Streamlit dashboard

```powershell
streamlit run app.py
```

1. **Upload & Inspect:** upload a JSON/YAML contract and optional previous spec; inspect operations, schemas, auth schemes, and changes.
2. **Generate & Review:** generate offline scenarios; filter by category/operation; inspect and download scenario JSON.
3. **Configure & Run:** set loopback base URL and optional token, select safe mode/mock AI, and run with live completion output.
4. **Analytics & AI Triage:** view run KPIs, endpoint/status/schema/category coverage, and failure diagnosis cards.
5. **Export & Download:** download the compiled suite, standalone HTML/JSON reports, and Allure result archive.

The UI holds the entered token in Streamlit session memory only. Sanitized Pytest progress is streamed into the execution log panel.

## Example generated artifacts

Representative, abbreviated artifacts are committed under `examples/`; actual output contains the full scenario and response schemas.

### Scenario JSON

```json
{
  "scenario_id": "createproduct-price-below-minimum",
  "operation_id": "createProduct",
  "method": "POST",
  "path": "/products",
  "category": "boundary",
  "description": "Price below minimum",
  "request_body": {"name": "desk lamp", "price": -0.99, "category": "home", "stock": 12},
  "expected_status": [400, 422],
  "expected_failure": true,
  "source": "deterministic",
  "field_path": "price"
}
```

### Compiled Pytest pattern

```python
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[item["scenario_id"] for item in SCENARIOS])
def test_api_scenario(scenario, base_url, auth_token, http_session, request):
    response = http_session.request(
        scenario["method"], base_url + scenario["path"],
        json=scenario.get("request_body"), timeout=10, allow_redirects=False,
    )
    assert response.status_code in scenario["expected_status"]
```

The real compiler additionally supports path/query parameters, multi-step create/read state checks, schema validation, telemetry scrubbing, and safe-mode filtering.

### AI failure diagnosis

```json
{
  "scenario_id": "createproduct-price-below-minimum",
  "summary": "Expected 400, 422; received 201.",
  "suspected_fields": ["price"],
  "remediation": "Compare the request with the operation's declared constraints and inspect the service validation logs.",
  "severity": "medium",
  "source": "mock"
}
```

## Error handling and security / PII governance

- Parsing errors identify invalid documents, unsupported versions, or unresolved local references; external references are not fetched.
- Scenario output is validated as a strict Pydantic model and checked against known operations and request fields before compilation.
- Provider errors are surfaced; there is no success-shaped fallback for failed AI calls. `--mock-ai` provides the explicit offline option.
- Pytest is invoked without a shell, has a request timeout, captures JUnit output, and reports child-process failures.
- Execution accepts only `localhost` and loopback IP URLs; credentials/query/fragment components in the target URL are rejected. Redirect following is disabled.
- Safe mode skips mutations by default; mutation execution needs an explicit flag and remains loopback-only.
- Authorization, API-key, password, token, and common PII-like keys are recursively masked before prompts, logs, JSON reports, and telemetry. Synthetic email values use the reserved `.test` domain.
- LLM prompts prohibit exploit payloads and real personal data. Generated security checks cover missing/invalid authentication only; they do not exercise SQL injection, XSS, BOLA, or other exploit behavior.
- Do not upload specs containing production secrets or real customer values. The application cannot identify every sensitive value embedded in descriptions or arbitrary field names.

## Tests

```powershell
pytest -q
```

The suite covers normalization/composition, circular references, deterministic boundaries and workflow generation, spec diffs, contract grounding, compilation, scrubbing, and loopback target enforcement. It does not call an external API.

## Roadmap

1. Add contract-aware multipart/form-data and richer Swagger 2 parameter conversion.
2. Add configurable schema assertion policies and OpenAPI 3.1 dialect-aware JSON Schema validation.
3. Stream execution events to the UI and add cancellation with graceful child-process handling.
4. Add signed artifact manifests, retention controls, and user-configurable PII policies.
5. Add isolated ephemeral local-service fixtures for end-to-end sample demonstrations.
6. Add broader provider contract tests and version-specific certification in CI.

## Portfolio / resume bullets

- Designed a database-free OpenAPI test-generation architecture combining deterministic constraint boundaries with Pydantic-validated LLM scenarios and spec-diff filtering.
- Built a Jinja2 compiler that emits parameterized Pytest suites with reusable sessions, contract assertions, multi-step state checks, timeouts, and telemetry.
- Implemented privacy-aware failure triage and atomic, timestamped JSON/HTML/Allure artifact persistence with endpoint, status, schema, and category coverage.
- Delivered a five-page Streamlit workflow and a safe local-only execution model with mutation gating, prompt/log scrubbing, and offline mock-AI support.

## Senior QA / AI Architect interview questions and answers

1. **Why combine deterministic rules with an LLM?**  
   Constraints such as `minimum`, `maxLength`, required fields, and primitive types have exact reproducible outputs; an LLM is better suited to realistic domain combinations. Separating them preserves repeatable core coverage while allowing controlled enrichment.
2. **How do you prevent hallucinated scenarios from becoming tests?**  
   The LLM returns a Pydantic `ScenarioBatch`; every operation is matched by ID/method/path and body/property references are checked against the parsed contract before compilation.
3. **How are cyclic schema references handled?**  
   Local JSON Pointers are recursively resolved with a reference stack. Repeated references become explicit circular markers rather than causing unbounded recursion; schema validation avoids those unresolved circular fragments.
4. **How would you make runs reproducible?**  
   Persist the normalized spec, exact scenarios, generated code, execution records, and provider/mock source into a timestamped immutable run directory, indexed atomically.
5. **How do you test stateful API behavior without a database?**  
   The scenario model can represent a create-then-read workflow. It captures the create response identifier, retrieves the created resource, and compares common response fields for state drift.
6. **What does safe execution mean here?**  
   The executor rejects non-loopback hosts and URL credentials, disables redirects, invokes Pytest without a shell, imposes request timeouts, and skips mutation methods by default. A deliberate mutation flag does not relax the loopback restriction.
7. **How is PII governance enforced?**  
   A recursive scrubber masks credential and common PII keys before LLM prompts and persisted reports/telemetry. Tests use synthetic values; operators are warned not to submit production secrets.
8. **How do you keep AI failure analysis grounded?**  
   The model receives only a scrubbed request/response, status, scenario, and operation contract excerpt, and returns a strict diagnosis schema. The offline mode describes the observed status without pretending to know server internals.
9. **How would you interpret coverage metrics?**  
   Endpoint coverage compares generated operation pairs to the parsed contract; status buckets count observed 2xx/4xx/5xx responses; property coverage tracks fields targeted by scenarios; category distribution shows the test mix. These are complementary and do not claim line coverage.
10. **How would you scale this architecture?**  
    Add isolated local service workers, parallelize operation groups with bounded concurrency, keep run artifacts immutable, and add retention/signing. Any move beyond loopback would require a separately designed allowlist and governance model, not an unrestricted base URL.
