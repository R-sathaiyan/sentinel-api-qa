"""End-to-end run orchestration and database-free artifact persistence."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.code_generator import generate_pytest_suite
from src.config import settings
from src.failure_analyzer import analyze_failures
from src.models import ApiSpec, TestScenario
from src.openapi_parser import changed_operation_ids, parse_openapi
from src.report_generator import build_report, write_allure_results, write_html_report, write_json
from src.scenario_generator import generate_scenarios
from src.security_guard import scrub
from src.test_executor import execute_pytest_suite
from src.test_executor import validate_execution_target


def _update_index(run_id: str, run_dir: Path, title: str, total: int) -> None:
    index_path = settings.runs_dir / "index.json"
    if index_path.exists():
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                raise ValueError("run index must be a list")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise RuntimeError(f"Unable to read run index {index_path}: {exc}") from exc
    else:
        data = []
    data.insert(0, {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "spec_title": title,
        "scenario_count": total,
        "artifact_dir": str(run_dir.relative_to(settings.root_dir)),
    })
    write_json(index_path, data)


def run_pipeline(
    source: str | Path | dict[str, Any], *, base_url: str = "http://127.0.0.1:8000",
    auth_token: str = "", mock_ai: bool = False, generate_only: bool = False,
    previous_spec: str | Path | dict[str, Any] | None = None,
    safe_mode: bool = True, allow_mutations: bool = False,
    include_llm: bool = True, log_callback: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run parsing, synthesis, codegen, optional execution, analysis, and reports."""
    spec = parse_openapi(source)
    if not generate_only:
        base_url = validate_execution_target(base_url)
    elif "@" in base_url.split("://", 1)[-1].split("/", 1)[0]:
        raise ValueError("base_url must not contain embedded credentials")
    operation_ids = None
    if previous_spec is not None:
        old_spec = parse_openapi(previous_spec)
        operation_ids = changed_operation_ids(old_spec, spec)
    scenarios = generate_scenarios(
        spec, mock_ai=mock_ai, include_llm=include_llm, operation_ids=operation_ids
    )
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    run_dir = settings.runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    write_json(run_dir / "parsed_spec.json", spec.model_dump(mode="json", by_alias=True))
    write_json(run_dir / "scenarios.json", [item.model_dump(mode="json") for item in scenarios])
    run_copy = run_dir / "generated_tests"
    generate_pytest_suite(scenarios, run_copy)
    suite_paths = generate_pytest_suite(scenarios, settings.generated_tests_dir)

    records = []
    if not generate_only and scenarios:
        records, _ = execute_pytest_suite(
            scenarios, run_copy, base_url, auth_token=auth_token,
            safe_mode=safe_mode, allow_mutations=allow_mutations,
            log_callback=log_callback,
        )
    write_json(run_dir / "execution_results.json", [item.model_dump(mode="json") for item in records])
    diagnoses = analyze_failures(spec, scenarios, records, mock_ai=mock_ai)
    write_json(run_dir / "ai_analysis.json", [item.model_dump(mode="json") for item in diagnoses])
    report = build_report(run_id, base_url, spec, scenarios, records)
    write_json(run_dir / "report.json", report.model_dump(mode="json"))
    write_html_report(run_dir / "report.html", report, diagnoses)
    write_allure_results(run_dir / "allure-results", report)
    _update_index(run_id, run_dir, spec.title, len(scenarios))
    return {
        "run_id": run_id, "run_dir": run_dir, "spec": spec, "scenarios": scenarios,
        "records": records, "diagnoses": diagnoses, "report": report,
        "suite_paths": suite_paths, "diff_operation_ids": sorted(operation_ids) if operation_ids is not None else None,
    }
