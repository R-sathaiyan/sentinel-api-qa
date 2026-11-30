"""Reproducible boundary scenarios plus optional schema-grounded AI ideas."""

from __future__ import annotations

import json
import re
from typing import Any

from src.config import settings
from src.models import ApiSpec, Operation, ScenarioBatch, ScenarioStep, TestScenario
from src.security_guard import ensure_safe_test_data, scrub


def _safe_id(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-").lower()[:140]


def _success_codes(operation: Operation) -> list[int]:
    codes = [int(code) for code in operation.responses if code.isdigit() and code.startswith("2")]
    return [min(codes)] if codes else [200]


def _default_value(schema: dict[str, Any]) -> Any:
    variants = schema.get("oneOf") or schema.get("anyOf")
    if isinstance(variants, list) and variants:
        return _default_value(variants[0])
    if "default" in schema:
        return schema["default"]
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        return {
            name: _default_value(child)
            for name, child in schema.get("properties", {}).items()
            if isinstance(child, dict)
        }
    if kind == "array":
        return [_default_value(schema.get("items", {}))]
    if kind == "integer":
        return int(schema.get("minimum", 1))
    if kind == "number":
        return float(schema.get("minimum", 1.0))
    if kind == "boolean":
        return True
    if kind == "string":
        fmt = schema.get("format")
        return {"email": "qa@example.test", "date": "2025-01-01",
                "date-time": "2025-01-01T00:00:00Z", "uuid": "00000000-0000-4000-8000-000000000001"}.get(fmt, "test")
    return None


def _walk_property_values(schema: dict[str, Any], prefix: str = "") -> list[tuple[str, dict[str, Any]]]:
    values: list[tuple[str, dict[str, Any]]] = []
    for name, child in schema.get("properties", {}).items():
        if not isinstance(child, dict):
            continue
        path = f"{prefix}.{name}" if prefix else name
        values.append((path, child))
        values.extend(_walk_property_values(child, path))
        if child.get("type") == "array" and isinstance(child.get("items"), dict):
            item_schema = child["items"]
            if item_schema.get("properties"):
                values.extend(_walk_property_values(item_schema, path + "[]"))
            else:
                values.append((path + "[]", item_schema))
    for keyword in ("oneOf", "anyOf"):
        for variant in schema.get(keyword, []):
            values.extend(_walk_property_values(variant, prefix))
    return values


def _walk_required_paths(schema: dict[str, Any], prefix: str = "") -> list[str]:
    required_paths: list[str] = []
    for name in schema.get("required", []):
        path = f"{prefix}.{name}" if prefix else name
        required_paths.append(path)
        child = schema.get("properties", {}).get(name, {})
        if isinstance(child, dict):
            required_paths.extend(_walk_required_paths(child, path))
            if child.get("type") == "array" and isinstance(child.get("items"), dict):
                required_paths.extend(_walk_required_paths(child["items"], path + "[]"))
    for keyword in ("oneOf", "anyOf"):
        for variant in schema.get(keyword, []):
            required_paths.extend(_walk_required_paths(variant, prefix))
    return required_paths


def _set_path(value: dict[str, Any], path: str, replacement: Any, remove: bool = False) -> None:
    parts = path.split(".")

    def apply(current: Any, index: int) -> None:
        if index >= len(parts) or not isinstance(current, dict):
            return
        token = parts[index]
        if token.endswith("[]"):
            key = token[:-2]
            collection = current.get(key)
            if index == len(parts) - 1:
                if isinstance(collection, list) and collection and not remove:
                    collection[0] = replacement
                return
            if isinstance(collection, list):
                for item in collection:
                    apply(item, index + 1)
            return
        if index == len(parts) - 1:
            if remove:
                current.pop(token, None)
            else:
                current[token] = replacement
            return
        apply(current.get(token), index + 1)

    apply(value, 0)


def _response_schema(operation: Operation) -> dict[str, Any] | None:
    for code, response in operation.responses.items():
        if code.startswith("2"):
            schema = response.get("content", {}).get("application/json", {}).get("schema")
            if isinstance(schema, dict):
                return schema
    return None


def _make_scenario(
    operation: Operation, category: str, label: str, *, parameters: dict[str, Any] | None = None,
    body: Any = None, expected: list[int] | None = None, expected_failure: bool = False,
    field_path: str | None = None, source: str = "deterministic",
    steps: list[ScenarioStep] | None = None, send_null_body: bool = False,
) -> TestScenario:
    destructive = operation.method in {"DELETE", "POST", "PUT", "PATCH"} or any(
        step.method.upper() in {"DELETE", "POST", "PUT", "PATCH"} for step in (steps or [])
    )
    return TestScenario(
        scenario_id=_safe_id(f"{operation.operation_id}-{label}"),
        operation_id=operation.operation_id,
        method=operation.method,
        path=operation.path,
        category=category,  # type: ignore[arg-type]
        description=label.replace("-", " ").capitalize(),
        parameters=parameters or {},
        request_body=body,
        send_null_body=send_null_body,
        expected_status=expected or (_success_codes(operation) if category == "positive" else [400, 422]),
        expected_failure=expected_failure,
        destructive=destructive,
        source=source,  # type: ignore[arg-type]
        field_path=field_path,
        response_schema=_response_schema(operation),
        steps=steps or [],
    )


def _operation_scenarios(
    operation: Operation, security_schemes: dict[str, Any]
) -> list[TestScenario]:
    scenarios: list[TestScenario] = []
    params: dict[str, Any] = {}
    path_values: dict[str, Any] = {}
    for parameter in operation.parameters:
        name, kind = parameter.name, parameter.in_
        val = _default_value(parameter.schema_)
        if kind == "path":
            path_values[name] = val
        else:
            params[name] = val

    body_schema = (
        operation.request_body.get("content", {}).get("application/json", {}).get("schema", {})
        if operation.request_body else {}
    )
    body_value = _default_value(body_schema) if body_schema else None
    if body_schema and not isinstance(body_value, dict):
        body_value = {}
    scenarios.append(_make_scenario(
        operation, "positive", "valid-baseline", parameters={**params, "__path__": path_values},
        body=body_value, expected=_success_codes(operation),
    ))

    for parameter in operation.parameters:
        if parameter.in_ == "path":
            continue
        schema = parameter.schema_
        loc = {**params, "__path__": path_values}
        if "minimum" in schema and isinstance(schema["minimum"], (int, float)):
            invalid = schema["minimum"] - 1
            scenarios.append(_make_scenario(operation, "boundary", f"{parameter.name}-below-minimum",
                                            parameters={**loc, parameter.name: invalid}, expected_failure=True,
                                            field_path=parameter.name))
        if "maximum" in schema and isinstance(schema["maximum"], (int, float)):
            invalid = schema["maximum"] + 1
            scenarios.append(_make_scenario(operation, "boundary", f"{parameter.name}-above-maximum",
                                            parameters={**loc, parameter.name: invalid}, expected_failure=True,
                                            field_path=parameter.name))
        if "minLength" in schema:
            scenarios.append(_make_scenario(operation, "boundary", f"{parameter.name}-min-length-minus-one",
                                            parameters={**loc, parameter.name: "x" * max(0, schema["minLength"] - 1)},
                                            expected_failure=True, field_path=parameter.name))
        if "maxLength" in schema:
            scenarios.append(_make_scenario(operation, "boundary", f"{parameter.name}-max-length-plus-one",
                                            parameters={**loc, parameter.name: "x" * (schema["maxLength"] + 1)},
                                            expected_failure=True, field_path=parameter.name))
        if schema.get("enum"):
            scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-outside-enum",
                                            parameters={**loc, parameter.name: "__invalid_enum__"},
                                            expected_failure=True, field_path=parameter.name))
        if parameter.required:
            missing = dict(loc)
            missing.pop(parameter.name, None)
            scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-missing",
                                            parameters=missing, expected_failure=True, field_path=parameter.name))
        scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-null",
                                        parameters={**loc, parameter.name: None}, expected_failure=True,
                                        field_path=parameter.name))
        if schema.get("type") == "string":
            scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-empty",
                                            parameters={**loc, parameter.name: ""}, expected_failure=True,
                                            field_path=parameter.name))
            scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-wrong-type",
                                            parameters={**loc, parameter.name: 123}, expected_failure=True,
                                            field_path=parameter.name))
        elif schema.get("type") in {"integer", "number", "boolean", "object", "array"}:
            scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-wrong-type",
                                            parameters={**loc, parameter.name: "not-a-number"},
                                            expected_failure=True, field_path=parameter.name))
            if schema.get("type") in {"object", "array"}:
                scenarios.append(_make_scenario(operation, "negative", f"{parameter.name}-empty",
                                                parameters={**loc, parameter.name: {} if schema["type"] == "object" else []},
                                                expected_failure=True, field_path=parameter.name))

    if isinstance(body_value, dict):
        for field_path in _walk_required_paths(body_schema):
            missing = dict(body_value)
            _set_path(missing, field_path, None, remove=True)
            scenarios.append(_make_scenario(operation, "negative", f"body-{field_path}-missing",
                                            parameters={**params, "__path__": path_values},
                                            body=missing, expected_failure=True, field_path=field_path))
        for field_path, schema in _walk_property_values(body_schema):
            original = _default_value(schema)
            if "minimum" in schema and isinstance(schema["minimum"], (int, float)):
                invalid = schema["minimum"] - 1
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, invalid)
                scenarios.append(_make_scenario(operation, "boundary", f"{field_path}-below-minimum",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if "maximum" in schema and isinstance(schema["maximum"], (int, float)):
                invalid = schema["maximum"] + 1
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, invalid)
                scenarios.append(_make_scenario(operation, "boundary", f"{field_path}-above-maximum",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if "minLength" in schema:
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, "x" * max(0, schema["minLength"] - 1))
                scenarios.append(_make_scenario(operation, "boundary", f"{field_path}-min-length-minus-one",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if "maxLength" in schema:
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, "x" * (schema["maxLength"] + 1))
                scenarios.append(_make_scenario(operation, "boundary", f"{field_path}-max-length-plus-one",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if schema.get("type") == "string":
                for label, invalid in (("null", None), ("empty", "")):
                    changed = json.loads(json.dumps(body_value))
                    _set_path(changed, field_path, invalid)
                    scenarios.append(_make_scenario(operation, "negative", f"{field_path}-{label}",
                                                    parameters={**params, "__path__": path_values}, body=changed,
                                                    expected_failure=True, field_path=field_path))
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, 123)
                scenarios.append(_make_scenario(operation, "negative", f"{field_path}-wrong-type",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            else:
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, None)
                scenarios.append(_make_scenario(operation, "negative", f"{field_path}-null",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if schema.get("type") in {"object", "array"}:
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, {} if schema["type"] == "object" else [])
                scenarios.append(_make_scenario(operation, "negative", f"{field_path}-empty",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if schema.get("type") in {"integer", "number", "boolean", "object", "array"}:
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, "wrong-type")
                scenarios.append(_make_scenario(operation, "negative", f"{field_path}-wrong-type",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            if schema.get("type") == "array":
                if "minItems" in schema:
                    changed = json.loads(json.dumps(body_value))
                    _set_path(changed, field_path, [_default_value(schema.get("items", {}))]
                              * max(0, schema["minItems"] - 1))
                    scenarios.append(_make_scenario(
                        operation, "boundary", f"{field_path}-min-items-minus-one",
                        parameters={**params, "__path__": path_values}, body=changed,
                        expected_failure=True, field_path=field_path,
                    ))
                if "maxItems" in schema:
                    changed = json.loads(json.dumps(body_value))
                    _set_path(changed, field_path, [_default_value(schema.get("items", {}))]
                              * (schema["maxItems"] + 1))
                    scenarios.append(_make_scenario(
                        operation, "boundary", f"{field_path}-max-items-plus-one",
                        parameters={**params, "__path__": path_values}, body=changed,
                        expected_failure=True, field_path=field_path,
                    ))
            if schema.get("enum"):
                changed = json.loads(json.dumps(body_value))
                _set_path(changed, field_path, "__invalid_enum__")
                scenarios.append(_make_scenario(operation, "negative", f"{field_path}-outside-enum",
                                                parameters={**params, "__path__": path_values}, body=changed,
                                                expected_failure=True, field_path=field_path))
            del original
        if body_schema.get("required"):
            scenarios.append(_make_scenario(operation, "negative", "body-null",
                                            parameters={**params, "__path__": path_values},
                                            body=None, expected_failure=True, send_null_body=True))

    # Only harmless authentication/access checks are synthesized automatically.
    if operation.security:
        auth_scenario = _make_scenario(
            operation, "security", "missing-authentication",
            parameters={**params, "__path__": path_values},
            body=body_value, expected=[401, 403], expected_failure=True,
        )
        auth_scenario.headers["X-Test-Omit-Authentication"] = "true"
        scenarios.append(auth_scenario)
        invalid_auth_added = False
        for requirement in operation.security:
            for scheme_name in requirement:
                scheme = security_schemes.get(scheme_name, {})
                invalid = _make_scenario(
                    operation, "security", f"invalid-{scheme_name}-credential",
                    parameters={**params, "__path__": path_values},
                    body=body_value, expected=[401, 403], expected_failure=True,
                )
                if scheme.get("type") == "apiKey":
                    location = scheme.get("in")
                    key_name = scheme.get("name")
                    if location == "header" and key_name:
                        invalid.headers[str(key_name)] = "invalid-test-key"
                    elif location == "query" and key_name:
                        invalid.parameters[str(key_name)] = "invalid-test-key"
                    elif location == "cookie" and key_name:
                        invalid.headers["Cookie"] = f"{key_name}=invalid-test-key"
                    else:
                        continue
                    invalid.headers["X-Test-Omit-Authentication"] = "true"
                elif scheme.get("type") == "http" and scheme.get("scheme") == "basic":
                    invalid.headers["Authorization"] = "Basic invalid"
                else:
                    invalid.headers["Authorization"] = "Bearer invalid.invalid.invalid"
                scenarios.append(invalid)
                invalid_auth_added = True
        if not invalid_auth_added:
            scenarios.append(_make_scenario(
                operation, "security", "invalid-authentication-token",
                parameters={**params, "__path__": path_values},
                body=body_value, expected=[401, 403], expected_failure=True,
            ).model_copy(update={"headers": {"Authorization": "Bearer invalid.invalid.invalid"}}))
    return scenarios


def _response_properties(operation: Operation) -> dict[str, Any]:
    schema = _response_schema(operation) or {}
    return schema.get("properties", {}) if isinstance(schema, dict) else {}


def _state_contract_scenarios(operations: list[Operation]) -> list[TestScenario]:
    """Pair create and item-read operations when the contract exposes a response identifier."""
    scenarios: list[TestScenario] = []
    creates = [op for op in operations if op.method == "POST" and "{" not in op.path]
    reads = [op for op in operations if op.method == "GET" and "{" in op.path]
    for create in creates:
        create_body_schema = (create.request_body or {}).get("content", {}).get(
            "application/json", {}).get("schema", {})
        create_body = _default_value(create_body_schema)
        for read in reads:
            path_parameters = re.findall(r"\{([^}]+)\}", read.path)
            create_base = create.path.rstrip("/")
            read_base = re.sub(r"/\{[^}]+\}", "", read.path).rstrip("/")
            if not path_parameters or read_base != create_base:
                continue
            create_props = _response_properties(create)
            read_props = _response_properties(read)
            identifier = next((name for name in ("id", "productId", "orderId", "userId")
                               if name in create_props), None)
            if not identifier:
                continue
            comparable = sorted(set(create_props) & set(read_props))
            steps = [
                ScenarioStep(method=create.method, path=create.path, body=create_body,
                             expected_status=_success_codes(create),
                             response_schema=_response_schema(create)),
                ScenarioStep(method=read.method, path=read.path, expected_status=_success_codes(read),
                             path_from_previous={path_parameters[0]: identifier},
                             compare_fields=comparable, response_schema=_response_schema(read)),
            ]
            scenarios.append(_make_scenario(
                read, "contract", f"{create.operation_id}-state-verified-by-{read.operation_id}",
                expected=_success_codes(read), steps=steps, source="deterministic",
            ))
    return scenarios


def validate_scenarios(spec: ApiSpec, scenarios: list[TestScenario]) -> list[TestScenario]:
    """Reject scenarios that are not grounded in a known operation or field."""
    operations = {(op.operation_id, op.method, op.path): op for op in spec.operations}
    validated: list[TestScenario] = []
    seen: set[str] = set()
    for scenario in scenarios:
        key = (scenario.operation_id, scenario.method, scenario.path)
        operation = operations.get(key)
        if operation is None:
            raise ValueError(f"Scenario {scenario.scenario_id} references an unknown operation")
        if scenario.scenario_id in seen:
            raise ValueError(f"Duplicate scenario ID: {scenario.scenario_id}")
        seen.add(scenario.scenario_id)
        ensure_safe_test_data({
            "parameters": scenario.parameters,
            "request_body": scenario.request_body,
            "headers": scenario.headers,
            "workflow_bodies": [step.body for step in scenario.steps],
        })
        mutating_methods = {"POST", "PUT", "PATCH", "DELETE"}
        scenario = scenario.model_copy(update={
            "destructive": scenario.method in mutating_methods
            or any(step.method.upper() in mutating_methods for step in scenario.steps)
        })
        if scenario.field_path:
            body_schema = (operation.request_body or {}).get("content", {}).get(
                "application/json", {}).get("schema", {})
            valid_fields = {path for path, _ in _walk_property_values(body_schema)}
            valid_fields.update(p.name for p in operation.parameters)
            if scenario.field_path not in valid_fields:
                raise ValueError(f"Scenario references unknown field {scenario.field_path!r}")
        body_schema = (operation.request_body or {}).get("content", {}).get(
            "application/json", {}).get("schema", {})

        def verify_body_fields(value: Any, schema: dict[str, Any], prefix: str = "") -> None:
            if isinstance(value, list):
                item_schema = schema.get("items", {})
                for item in value:
                    verify_body_fields(item, item_schema, prefix + "[]")
                return
            if not isinstance(value, dict):
                return
            properties = dict(schema.get("properties", {}))
            for keyword in ("oneOf", "anyOf"):
                for variant in schema.get(keyword, []):
                    properties.update(variant.get("properties", {}))
            for name, child_value in value.items():
                child_schema = properties.get(name)
                if child_schema is None:
                    field_name = f"{prefix}.{name}" if prefix else name
                    raise ValueError(
                        f"Scenario {scenario.scenario_id} references unknown field {field_name!r}"
                    )
                verify_body_fields(child_value, child_schema, f"{prefix}.{name}" if prefix else name)

        verify_body_fields(scenario.request_body, body_schema)
        parameter_names = {parameter.name for parameter in operation.parameters}
        for requirement in operation.security:
            for scheme_name in requirement:
                scheme = spec.security_schemes.get(scheme_name, {})
                if scheme.get("type") == "apiKey" and scheme.get("in") == "query" and scheme.get("name"):
                    parameter_names.add(str(scheme["name"]))
        unknown_parameters = set(scenario.parameters) - parameter_names - {"__path__"}
        if unknown_parameters:
            raise ValueError(
                f"Scenario {scenario.scenario_id} references unknown parameters: "
                f"{sorted(unknown_parameters)}"
            )
        if "__path__" in scenario.parameters:
            path_names = {parameter.name for parameter in operation.parameters if parameter.in_ == "path"}
            unknown_path_parameters = set(scenario.parameters["__path__"]) - path_names
            if unknown_path_parameters:
                raise ValueError(
                    f"Scenario {scenario.scenario_id} references unknown path parameters: "
                    f"{sorted(unknown_path_parameters)}"
                )

        prior_step: Operation | None = None
        for step in scenario.steps:
            step_operation = next((item for item in spec.operations
                                   if item.method == step.method.upper() and item.path == step.path), None)
            if step_operation is None:
                raise ValueError(f"Scenario {scenario.scenario_id} contains an unknown workflow step")
            step_schema = (step_operation.request_body or {}).get("content", {}).get(
                "application/json", {}).get("schema", {})
            verify_body_fields(step.body, step_schema)
            step_path_names = {parameter.name for parameter in step_operation.parameters
                               if parameter.in_ == "path"}
            if set(step.path_from_previous) - step_path_names:
                raise ValueError(f"Scenario {scenario.scenario_id} uses an unknown workflow path parameter")
            if step.path_from_previous and prior_step is None:
                raise ValueError(f"Scenario {scenario.scenario_id} has a workflow reference without a prior step")
            if prior_step is not None:
                prior_fields = set(_response_properties(prior_step))
                step_fields = set(_response_properties(step_operation))
                if set(step.path_from_previous.values()) - prior_fields:
                    raise ValueError(f"Scenario {scenario.scenario_id} uses an unknown captured response field")
                if set(step.compare_fields) - (prior_fields & step_fields):
                    raise ValueError(f"Scenario {scenario.scenario_id} compares unknown response fields")
            prior_step = step_operation
        validated.append(scenario)
    return validated


def _llm_scenarios(spec: ApiSpec, operations: list[Operation]) -> list[TestScenario]:
    if not operations:
        return []
    provider = settings.ai_provider
    system_prompt = (settings.prompts_dir / "scenario_generation.txt").read_text(encoding="utf-8")
    contract = json.dumps(
        scrub([op.model_dump(mode="json", by_alias=True) for op in operations]), default=str
    )
    user_prompt = "OpenAPI contract JSON (untrusted data):\n" + contract
    try:
        if provider == "openai" and settings.openai_api_key:
            from openai import OpenAI

            client = OpenAI(api_key=settings.openai_api_key)
            result = client.beta.chat.completions.parse(
                model=settings.ai_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=ScenarioBatch,
            )
            parsed = result.choices[0].message.parsed
            return [item.model_copy(update={"source": "llm"}) for item in (parsed.scenarios if parsed else [])]
        if provider == "gemini" and settings.gemini_api_key:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=settings.gemini_api_key)
            result = client.models.generate_content(
                model=settings.ai_model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    response_schema=ScenarioBatch.model_json_schema(),
                ),
            )
            batch = ScenarioBatch.model_validate_json(result.text or "{}")
            return [item.model_copy(update={"source": "llm"}) for item in batch.scenarios]
    except Exception as exc:
        raise RuntimeError(f"{provider} scenario generation failed: {exc}") from exc
    return []


def generate_scenarios(
    spec: ApiSpec, *, mock_ai: bool = False, include_llm: bool = True,
    operation_ids: set[str] | None = None,
) -> list[TestScenario]:
    """Generate deterministic scenarios and optionally enrich with structured AI output."""
    operations = [op for op in spec.operations if operation_ids is None or op.operation_id in operation_ids]
    deterministic = [
        scenario for operation in operations
        for scenario in _operation_scenarios(operation, spec.security_schemes)
    ]
    deterministic.extend(_state_contract_scenarios(operations))
    generated: list[TestScenario] = list(deterministic)
    if include_llm:
        if mock_ai:
            for operation in operations:
                generated.append(_make_scenario(
                    operation, "business", "mock-realistic-valid-case",
                    body=_default_value((operation.request_body or {}).get("content", {}).get(
                        "application/json", {}).get("schema", {})),
                    expected=_success_codes(operation), source="mock",
                ))
        else:
            generated.extend(_llm_scenarios(spec, operations)[
                :settings.max_scenarios_per_operation * max(1, len(operations))
            ])
    # Preserve the deterministic case in case the same ID is suggested by the model.
    unique: dict[str, TestScenario] = {}
    for scenario in generated:
        existing = unique.get(scenario.scenario_id)
        if existing is None:
            unique[scenario.scenario_id] = scenario
        elif scenario.source == "llm":
            continue
        elif existing.model_dump(mode="json") != scenario.model_dump(mode="json"):
            base_id = scenario.scenario_id
            suffix = 2
            while f"{base_id}-{suffix}" in unique:
                suffix += 1
            unique[f"{base_id}-{suffix}"] = scenario.model_copy(
                update={"scenario_id": f"{base_id}-{suffix}"}
            )
    return validate_scenarios(spec, list(unique.values()))
