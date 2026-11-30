"""Coverage metrics and self-contained HTML/JSON/Allure report artifacts."""

from __future__ import annotations

import html
import json
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from src.models import ApiSpec, ExecutionRecord, FailureDiagnosis, Operation, RunReport, TestScenario
from src.security_guard import scrub


def build_report(
    run_id: str, base_url: str, spec: ApiSpec, scenarios: list[TestScenario],
    records: list[ExecutionRecord],
) -> RunReport:
    covered = {f"{record.method} {record.url}" for record in records}
    expected_endpoints = {f"{op.method} {op.path}" for op in spec.operations}
    categories = Counter(s.category for s in scenarios)
    status_groups = Counter(
        f"{(record.actual_status or 0) // 100}xx" for record in records if record.actual_status
    )
    schema_fields: set[str] = set()
    for operation in spec.operations:
        schema = (operation.request_body or {}).get("content", {}).get(
            "application/json", {}).get("schema", {})
        schema_fields.update(
            f"{operation.operation_id}.{field}" for field in _schema_property_paths(schema)
        )
    covered_fields = {
        f"{scenario.operation_id}.{scenario.field_path}"
        for scenario in scenarios if scenario.field_path
    }
    for scenario in scenarios:
        body = scenario.request_body
        covered_fields.update(
            f"{scenario.operation_id}.{field}" for field in _body_property_paths(body)
        )
        if scenario.response_schema and scenario.category in {"positive", "business", "contract"}:
            covered_fields.update(
                f"{scenario.operation_id}.{field}"
                for field in _schema_property_paths(scenario.response_schema)
            )
        for step in scenario.steps:
            step_operation = next((item for item in spec.operations
                                   if item.method == step.method.upper() and item.path == step.path), None)
            if step_operation is not None:
                covered_fields.update(
                    f"{step_operation.operation_id}.{field}" for field in _body_property_paths(step.body)
                )
                response_schema = _response_schema_for_operation(step_operation)
                if response_schema:
                    covered_fields.update(
                        f"{step_operation.operation_id}.{field}"
                        for field in _schema_property_paths(response_schema)
                    )
    counts = Counter(record.status for record in records)
    return RunReport(
        run_id=run_id,
        base_url=base_url,
        total=len(records),
        passed=counts["passed"],
        failed=counts["failed"],
        skipped=counts["skipped"],
        errors=counts["error"],
        endpoint_coverage={
            "covered": len({f"{s.method} {s.path}" for s in scenarios}),
            "total": len(expected_endpoints),
            "percent": round(100 * len({f"{s.method} {s.path}" for s in scenarios}) /
                             max(1, len(expected_endpoints)), 2),
            "operations": sorted(expected_endpoints),
        },
        status_code_coverage={key: status_groups[key] for key in ("2xx", "4xx", "5xx")},
        schema_property_coverage={
            "covered": len(covered_fields & schema_fields), "total": len(schema_fields),
            "percent": round(100 * len(covered_fields & schema_fields) / max(1, len(schema_fields)), 2),
            "fields": sorted(covered_fields & schema_fields),
        },
        category_distribution=dict(categories),
        records=records,
    )


def _schema_property_paths(schema: dict[str, Any], prefix: str = "") -> set[str]:
    result: set[str] = set()
    for name, child in schema.get("properties", {}).items():
        path = f"{prefix}.{name}" if prefix else name
        result.add(path)
        if isinstance(child, dict):
            result.update(_schema_property_paths(child, path))
            if child.get("type") == "array" and isinstance(child.get("items"), dict):
                result.update(_schema_property_paths(child["items"], path + "[]"))
    for keyword in ("oneOf", "anyOf"):
        for variant in schema.get(keyword, []):
            result.update(_schema_property_paths(variant, prefix))
    return result


def _body_property_paths(value: Any, prefix: str = "") -> set[str]:
    result: set[str] = set()
    if isinstance(value, dict):
        for name, child in value.items():
            path = f"{prefix}.{name}" if prefix else name
            result.add(path)
            result.update(_body_property_paths(child, path))
    elif isinstance(value, list):
        for child in value:
            result.update(_body_property_paths(child, prefix + "[]"))
    return result


def _response_schema_for_operation(operation: Operation) -> dict[str, Any] | None:
    for code, response in operation.responses.items():
        if code.startswith("2"):
            schema = response.get("content", {}).get("application/json", {}).get("schema")
            if isinstance(schema, dict):
                return schema
    return None


def write_json(path: Path, value: Any) -> None:
    """Atomically persist JSON in the same directory as the destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(scrub(value), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    temporary.replace(path)


def write_html_report(path: Path, report: RunReport, diagnoses: list[FailureDiagnosis]) -> None:
    failures = "".join(
        "<article><h3>" + html.escape(item.scenario_id) + "</h3><p>" +
        html.escape(str(scrub(item.summary))) + "</p><p><strong>Remediation:</strong> " +
        html.escape(str(scrub(item.remediation))) + "</p></article>"
        for item in diagnoses
    ) or "<p>No failure diagnoses for this run.</p>"
    body = f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>API Test Run {html.escape(report.run_id)}</title>
<style>body{{font:16px system-ui;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#18212b}}
article{{border:1px solid #ccd5df;border-radius:8px;padding:1rem;margin:1rem 0}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccd5df;padding:.5rem}}</style>
<h1>AI API Test Generator</h1><p>Run: {html.escape(report.run_id)} · Target: {html.escape(str(scrub(report.base_url)))}</p>
<h2>Execution</h2><table><tr><th>Total</th><th>Passed</th><th>Failed</th><th>Skipped</th><th>Errors</th></tr>
<tr><td>{report.total}</td><td>{report.passed}</td><td>{report.failed}</td><td>{report.skipped}</td><td>{report.errors}</td></tr></table>
<h2>Coverage</h2><pre>{html.escape(json.dumps({
    "endpoint": report.endpoint_coverage, "status_codes": report.status_code_coverage,
    "schema_properties": report.schema_property_coverage,
    "categories": report.category_distribution
}, indent=2))}</pre><h2>AI failure analysis</h2>{failures}</html>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(body, encoding="utf-8")
    temporary.replace(path)


def write_allure_results(directory: Path, report: RunReport) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    now = int(time.time() * 1000)
    for record in report.records:
        result = {
            "uuid": uuid.uuid4().hex,
            "historyId": record.scenario_id,
            "testCaseId": record.scenario_id,
            "name": record.scenario_id,
            "fullName": f"{record.method} {record.url}",
            "status": "skipped" if record.status == "skipped" else
                      ("failed" if record.status in {"failed", "error"} else "passed"),
            "statusDetails": {"message": record.error or ""},
            "stage": "finished",
            "start": now - int(record.duration_ms),
            "stop": now,
            "labels": [{"name": "suite", "value": "AI API Test Generator"},
                       {"name": "host", "value": "loopback"}],
            "parameters": [{"name": "method", "value": record.method}],
            "attachments": [],
        }
        write_json(directory / f"{result['uuid']}-result.json", result)
