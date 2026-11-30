"""Focused parser, scenario-grounding, compiler, diff, and safety checks."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.code_generator import generate_pytest_suite
from src.models import TestScenario
from src.openapi_parser import OpenApiParseError, changed_operation_ids, parse_openapi
from src.pipeline import run_pipeline
from src.scenario_generator import generate_scenarios, validate_scenarios
from src.security_guard import ensure_safe_test_data, scrub
from src.test_executor import execute_pytest_suite, validate_execution_target

ROOT = Path(__file__).resolve().parents[1]


def test_openapi_30_nested_refs_and_composition_are_normalized() -> None:
    spec = parse_openapi(ROOT / "specs" / "ecommerce_api_v1.yaml")
    create = next(operation for operation in spec.operations if operation.operation_id == "createProduct")
    schema = create.request_body["content"]["application/json"]["schema"]
    assert schema["properties"]["price"]["minimum"] == 0.01
    assert set(schema["required"]) >= {"name", "price", "category", "stock"}
    assert "bearerAuth" in spec.security_schemes
    assert spec.schemas["Product"]["properties"]["id"]["format"] == "uuid"


def test_circular_refs_stop_safely_and_external_versions_rejected() -> None:
    document: dict[str, Any] = {
        "openapi": "3.1.0", "info": {"title": "Recursive", "version": "1"},
        "paths": {"/nodes": {"get": {"responses": {"200": {"description": "ok"}}}}},
        "components": {"schemas": {"Node": {"type": "object", "properties": {
            "child": {"$ref": "#/components/schemas/Node"},
        }}}},
    }
    spec = parse_openapi(document)
    assert spec.schemas["Node"]["properties"]["child"]["properties"]["child"]["circular"] is True
    with pytest.raises(OpenApiParseError):
        parse_openapi({"openapi": "2.0", "paths": {}})


def test_oneof_is_preserved_and_array_item_boundaries_are_generated() -> None:
    document: dict[str, Any] = {
        "openapi": "3.1.0", "info": {"title": "Shapes", "version": "1"},
        "paths": {
            "/orders": {"post": {
                "operationId": "createOrder",
                "requestBody": {"required": True, "content": {"application/json": {
                    "schema": {"type": "object", "required": ["items"], "properties": {
                        "items": {"type": "array", "minItems": 1, "items": {
                            "type": "object", "required": ["quantity"], "properties": {
                                "quantity": {"type": "integer", "minimum": 1},
                            },
                        }},
                    }},
                }}},
                "responses": {"201": {"description": "created"}},
            }},
            "/shape": {"get": {"operationId": "getShape", "responses": {
                "200": {"description": "shape", "content": {"application/json": {
                    "schema": {"oneOf": [
                        {"type": "object", "properties": {"circle": {"type": "number"}}},
                        {"type": "object", "properties": {"square": {"type": "number"}}},
                    ]},
                }}},
            }}},
        },
    }
    spec = parse_openapi(document)
    shape = next(op for op in spec.operations if op.operation_id == "getShape")
    response_schema = shape.responses["200"]["content"]["application/json"]["schema"]
    assert len(response_schema["oneOf"]) == 2
    scenarios = generate_scenarios(spec, include_llm=False)
    assert any(item.field_path == "items[].quantity" and isinstance(item.request_body, dict)
               and item.request_body["items"][0].get("quantity") == 0 for item in scenarios)


def test_swagger_20_body_parameters_and_security_are_normalized() -> None:
    swagger: dict[str, Any] = {
        "swagger": "2.0", "info": {"title": "Legacy", "version": "1"},
        "host": "localhost:9000", "basePath": "/v1", "schemes": ["http"],
        "security": [{"apiKey": []}],
        "securityDefinitions": {"apiKey": {"type": "apiKey", "name": "X-API-Key", "in": "header"}},
        "paths": {"/items": {"post": {
            "operationId": "createItem",
            "parameters": [{"name": "payload", "in": "body", "required": True,
                            "schema": {"$ref": "#/definitions/Item"}}],
            "responses": {"201": {"description": "created", "schema": {"$ref": "#/definitions/Item"}}},
        }}},
        "definitions": {"Item": {"type": "object", "required": ["name"], "properties": {
            "name": {"type": "string", "minLength": 2},
        }}},
    }
    spec = parse_openapi(swagger)
    operation = spec.operations[0]
    assert spec.servers == ["http://localhost:9000/v1"]
    assert operation.request_body["content"]["application/json"]["schema"]["properties"]["name"]["minLength"] == 2
    assert "apiKey" in spec.security_schemes
    scenarios = generate_scenarios(spec, include_llm=False)
    assert any(item.headers.get("X-API-Key") == "invalid-test-key" for item in scenarios)


def test_deterministic_cases_cover_boundaries_and_workflow_contract() -> None:
    spec = parse_openapi(ROOT / "specs" / "ecommerce_api_v1.yaml")
    scenarios = generate_scenarios(spec, mock_ai=True, include_llm=False)
    product_cases = [item for item in scenarios if item.operation_id == "createProduct"]
    assert any(item.field_path == "price" and isinstance(item.request_body, dict)
               and item.request_body.get("price") == -0.99
               for item in product_cases)
    assert any(item.field_path == "name" and isinstance(item.request_body, dict)
               and item.request_body.get("name") == "xx"
               for item in product_cases)
    assert any(item.category == "contract" and len(item.steps) == 2 for item in scenarios)
    assert any(item.scenario_id.endswith("missing-authentication") for item in scenarios)


def test_diff_only_includes_added_or_changed_operations() -> None:
    old = parse_openapi(ROOT / "specs" / "ecommerce_api_v1.yaml")
    new = parse_openapi(ROOT / "specs" / "ecommerce_api_v2.yaml")
    changed = changed_operation_ids(old, new)
    assert "listProducts" in changed
    assert "createProduct" in changed
    assert "deleteProduct" not in changed


def test_scenario_grounding_rejects_unknown_endpoints() -> None:
    spec = parse_openapi(ROOT / "specs" / "ecommerce_api_v1.yaml")
    invalid = TestScenario(
        scenario_id="not-real", operation_id="unknown", method="GET", path="/private",
        category="positive", description="not grounded",
    )
    with pytest.raises(ValueError, match="unknown operation"):
        validate_scenarios(spec, [invalid])


def test_scenario_guard_rejects_active_injection_payloads() -> None:
    with pytest.raises(ValueError, match="disallowed active"):
        ensure_safe_test_data({"query": "' OR 1=1 --"})
    with pytest.raises(ValueError, match="disallowed active"):
        ensure_safe_test_data({"label": "<script>alert(1)</script>"})


def test_compiler_renders_valid_parameterized_python(tmp_path: Path) -> None:
    spec = parse_openapi(ROOT / "specs" / "ecommerce_api_v1.yaml")
    scenarios = generate_scenarios(spec, mock_ai=True, include_llm=False)
    generated = generate_pytest_suite(scenarios[:5], tmp_path)
    assert generated
    for path in generated:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    assert any("@pytest.mark.parametrize" in path.read_text(encoding="utf-8") for path in generated)


def test_execution_target_is_loopback_only_and_scrubbing_masks_secrets() -> None:
    assert validate_execution_target("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    with pytest.raises(ValueError, match="loopback"):
        validate_execution_target("https://example.com")
    with pytest.raises(ValueError):
        validate_execution_target("http://user:password@localhost")
    assert scrub({"Authorization": "Bearer abc", "email": "qa@example.test"}) == {
        "Authorization": "[REDACTED]", "email": "[REDACTED]",
    }


def test_generated_suite_executes_and_returns_junit_telemetry(tmp_path: Path) -> None:
    post_calls: list[bool] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:
            post_calls.append(True)
            self.send_response(201)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        spec = parse_openapi({
            "openapi": "3.0.3", "info": {"title": "Health", "version": "1"},
            "paths": {
                "/health": {"get": {"operationId": "health",
                    "responses": {"200": {"description": "ok", "content": {
                        "application/json": {"schema": {"type": "object", "properties": {
                            "ok": {"type": "boolean"},
                        }}}}}}}},
                "/write": {"post": {"operationId": "write",
                    "responses": {"201": {"description": "created"}}}},
            },
        })
        scenarios = generate_scenarios(spec, include_llm=False)
        suite = tmp_path / "suite"
        suite.mkdir()
        generate_pytest_suite(scenarios, suite)
        live_log: list[str] = []
        records, _ = execute_pytest_suite(
            scenarios, suite, f"http://127.0.0.1:{server.server_port}",
            log_callback=live_log.append,
        )
        by_id = {record.scenario_id: record for record in records}
        assert by_id["health-valid-baseline"].status == "passed"
        assert by_id["health-valid-baseline"].actual_status == 200
        assert by_id["health-valid-baseline"].response["body"] == {"ok": True}
        assert by_id["write-valid-baseline"].status == "skipped"
        assert post_calls == []
        assert any("health-valid-baseline" in line for line in live_log)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_pipeline_persists_complete_run_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    run_root = tmp_path / "runs"
    monkeypatch.setattr(
        "src.pipeline.settings",
        SimpleNamespace(
            runs_dir=run_root,
            root_dir=tmp_path,
            generated_tests_dir=tmp_path / "generated_tests",
        ),
    )
    document: dict[str, Any] = {
        "openapi": "3.0.3", "info": {"title": "Health", "version": "1"},
        "paths": {"/health": {"get": {"operationId": "health",
            "responses": {"200": {"description": "ok", "content": {
                "application/json": {"schema": {"type": "object", "properties": {
                    "ok": {"type": "boolean"},
                }}}}}}}}},
    }
    try:
        result = run_pipeline(
            document, base_url=f"http://127.0.0.1:{server.server_port}",
            include_llm=False, mock_ai=True,
        )
        run_dir = result["run_dir"]
        expected_files = {
            "parsed_spec.json", "scenarios.json", "execution_results.json",
            "ai_analysis.json", "report.json", "report.html",
        }
        assert expected_files.issubset({path.name for path in run_dir.iterdir()})
        assert list((run_dir / "allure-results").glob("*-result.json"))
        assert result["report"].passed == 1
        assert (run_root / "index.json").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
