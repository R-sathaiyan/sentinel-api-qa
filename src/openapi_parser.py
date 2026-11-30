"""OpenAPI/Swagger loading, normalization, and endpoint diffing."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from src.models import ApiSpec, Operation

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


class OpenApiParseError(ValueError):
    """Raised when an input document cannot be normalized."""


def _merge_schemas(items: list[Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    properties: dict[str, Any] = {}
    required: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            if key == "properties" and isinstance(value, dict):
                for name, schema in value.items():
                    if name in properties and isinstance(properties[name], dict) and isinstance(schema, dict):
                        properties[name] = _merge_schemas([properties[name], schema])
                    else:
                        properties[name] = schema
            elif key == "required" and isinstance(value, list):
                required.extend(value)
            elif key in {"minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties"}:
                previous = merged.get(key)
                merged[key] = max(previous, value) if isinstance(previous, (int, float)) else value
            elif key in {"maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties"}:
                previous = merged.get(key)
                merged[key] = min(previous, value) if isinstance(previous, (int, float)) else value
            elif key == "enum" and isinstance(value, list):
                previous = merged.get(key)
                merged[key] = [entry for entry in previous if entry in value] if isinstance(previous, list) else value
            elif key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = _merge_schemas([merged[key], value])
            else:
                merged[key] = value
    if properties:
        merged["properties"] = properties
    if required:
        merged["required"] = list(dict.fromkeys(required))
    return merged


def _resolve(value: Any, document: dict[str, Any], stack: tuple[str, ...] = ()) -> Any:
    if isinstance(value, list):
        return [_resolve(item, document, stack) for item in value]
    if not isinstance(value, dict):
        return value

    ref = value.get("$ref")
    if ref is not None and (not isinstance(ref, str) or not ref.startswith("#/")):
        raise OpenApiParseError(f"Only local JSON Pointer references are supported: {ref}")
    if isinstance(ref, str):
        if ref in stack:
            return {"$ref": ref, "circular": True}
        target: Any = document
        try:
            for part in ref[2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError) as exc:
            raise OpenApiParseError(f"Unresolvable local reference: {ref}") from exc
        resolved = _resolve(target, document, stack + (ref,))
        siblings = {k: v for k, v in value.items() if k != "$ref"}
        return _merge_schemas([resolved, _resolve(siblings, document, stack)]) if siblings else resolved

    result = {key: _resolve(item, document, stack) for key, item in value.items()
              if key not in {"allOf", "oneOf", "anyOf"}}
    all_of = value.get("allOf")
    if isinstance(all_of, list):
        branches = [_resolve(item, document, stack) for item in all_of]
        result = _merge_schemas([result, *branches])
        result["allOf"] = branches
    for keyword in ("oneOf", "anyOf"):
        choices = value.get(keyword)
        if isinstance(choices, list):
            branches = [_resolve(item, document, stack) for item in choices]
            result[keyword] = branches
            result["x-composition"] = keyword
            result["x-variants"] = branches
    return result


def _schema_for_parameter(parameter: dict[str, Any], swagger: bool) -> dict[str, Any]:
    if isinstance(parameter.get("schema"), dict):
        return parameter["schema"]
    if swagger:
        return {key: value for key, value in parameter.items()
                if key in {"type", "format", "enum", "minimum", "maximum", "minLength",
                           "maxLength", "pattern", "items", "default"}}
    return {}


def _normalize_document(document: dict[str, Any]) -> ApiSpec:
    swagger = str(document.get("swagger", "")).startswith("2.")
    version = document.get("openapi") or document.get("swagger") or ""
    if not swagger and not str(version).startswith(("3.0", "3.1")):
        raise OpenApiParseError("Supported document versions are Swagger 2.0 and OpenAPI 3.0/3.1")
    if not isinstance(document.get("info", {}), dict):
        raise OpenApiParseError("OpenAPI info must be an object")

    operations: list[Operation] = []
    paths = document.get("paths")
    if not isinstance(paths, dict):
        raise OpenApiParseError("OpenAPI document must contain a paths object")

    for path, path_item_raw in paths.items():
        path_item = _resolve(path_item_raw, document)
        if not isinstance(path_item, dict):
            continue
        common_parameters = path_item.get("parameters", [])
        for method, raw_operation in path_item.items():
            if method.lower() not in HTTP_METHODS or not isinstance(raw_operation, dict):
                continue
            operation = _resolve(raw_operation, document)
            combined = {p.get("name", "") + ":" + p.get("in", ""): p
                        for p in [*common_parameters, *operation.get("parameters", [])]
                        if isinstance(p, dict)}
            parameters = []
            for parameter in combined.values():
                normalized = {
                    "name": parameter.get("name", "unnamed"),
                    "in": parameter.get("in", "query"),
                    "required": bool(parameter.get("required", False)),
                    "schema": _schema_for_parameter(parameter, swagger),
                    "description": parameter.get("description", ""),
                }
                parameters.append(normalized)

            request_body = operation.get("requestBody")
            if swagger:
                body_param = next((p for p in operation.get("parameters", [])
                                   if p.get("in") == "body"), None)
                if body_param:
                    request_body = {
                        "required": bool(body_param.get("required", False)),
                        "content": {"application/json": {"schema": body_param.get("schema", {})}},
                    }
                elif not request_body:
                    form = [p for p in operation.get("parameters", [])
                            if p.get("in") == "formData"]
                    if form:
                        request_body = {"required": False, "content": {"application/x-www-form-urlencoded": {
                            "schema": {"type": "object", "properties": {
                                p["name"]: _schema_for_parameter(p, True) for p in form
                            }}}}}
            responses = operation.get("responses", {})
            if not isinstance(responses, dict):
                raise OpenApiParseError(f"Responses for {method.upper()} {path} must be an object")
            normalized_responses: dict[str, Any] = {}
            for code, response in responses.items():
                response = response if isinstance(response, dict) else {}
                if swagger:
                    response_schema = response.get("schema")
                    content = {"application/json": {"schema": response_schema}} if response_schema else {}
                    normalized_responses[str(code)] = {"description": response.get("description", ""),
                                                        "content": content}
                else:
                    normalized_responses[str(code)] = response

            operation_id = str(operation.get("operationId") or
                               f"{method.lower()}_{re.sub(r'[^a-zA-Z0-9]+', '_', path).strip('_')}")
            operations.append(Operation(
                operation_id=operation_id,
                method=method.upper(),
                path=path,
                summary=operation.get("summary", operation.get("description", "")),
                parameters=parameters,
                request_body=request_body,
                responses=normalized_responses,
                security=operation.get("security", document.get("security", [])),
                tags=operation.get("tags", []),
            ))

    if not operations:
        raise OpenApiParseError("No HTTP operations were found in paths")
    schemes = document.get("components", {}).get("securitySchemes", {})
    if swagger:
        schemes = document.get("securityDefinitions", {})
    servers = [item.get("url", "") for item in document.get("servers", []) if item.get("url")]
    if swagger:
        scheme = document.get("schemes", ["https"])
        host = document.get("host", "")
        base_path = document.get("basePath", "")
        servers = [f"{scheme[0]}://{host}{base_path}"] if host else []
    info = document.get("info", {})
    schemas = document.get("components", {}).get("schemas", {})
    if swagger:
        schemas = document.get("definitions", {})
    schemas = _resolve(schemas, document)
    return ApiSpec(
        title=info.get("title", "Untitled API"),
        version=str(info.get("version", "unknown")),
        source_format=str(version),
        servers=servers,
        operations=operations,
        schemas=schemas,
        security_schemes=schemes,
    )


def parse_openapi(source: str | Path | dict[str, Any]) -> ApiSpec:
    """Parse JSON/YAML file, YAML/JSON string, or already-loaded document."""
    if isinstance(source, dict):
        raw = source
    else:
        path = Path(source) if isinstance(source, Path) else None
        try:
            text = path.read_text(encoding="utf-8") if path else str(source)
            raw = json.loads(text) if text.lstrip().startswith(("{", "[")) else yaml.safe_load(text)
        except (OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
            raise OpenApiParseError(f"Unable to read OpenAPI document: {exc}") from exc
    if not isinstance(raw, dict):
        raise OpenApiParseError("OpenAPI document root must be an object")
    return _normalize_document(raw)


def operation_fingerprint(operation: Operation) -> str:
    payload = operation.model_dump(mode="json", by_alias=True)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def changed_operation_ids(previous: ApiSpec, current: ApiSpec) -> set[str]:
    """Return current operation IDs that are new or materially changed."""
    old = {(op.method, op.path): operation_fingerprint(op) for op in previous.operations}
    return {op.operation_id for op in current.operations
            if old.get((op.method, op.path)) != operation_fingerprint(op)}
