"""Structured, scrubbed AI-assisted test failure triage."""

from __future__ import annotations

import json
from typing import Any

from src.config import settings
from src.models import ApiSpec, ExecutionRecord, FailureDiagnosis, TestScenario
from src.security_guard import scrub


def _operation_snippet(spec: ApiSpec, scenario: TestScenario) -> dict[str, Any]:
    operation = next((item for item in spec.operations if item.operation_id == scenario.operation_id), None)
    return operation.model_dump(mode="json", by_alias=True) if operation else {}


def analyze_failures(
    spec: ApiSpec, scenarios: list[TestScenario], records: list[ExecutionRecord], *, mock_ai: bool = False
) -> list[FailureDiagnosis]:
    failures = [record for record in records if record.status in {"failed", "error"}]
    if not failures:
        return []
    scenario_by_id = {scenario.scenario_id: scenario for scenario in scenarios}
    diagnoses: list[FailureDiagnosis] = []
    for record in failures:
        scenario = scenario_by_id.get(record.scenario_id)
        if scenario is None:
            continue
        evidence = scrub({
            "scenario": scenario.model_dump(mode="json"),
            "request": record.request,
            "response": record.response,
            "actual_status": record.actual_status,
            "expected_status": record.expected_status,
            "error": record.error,
            "contract": _operation_snippet(spec, scenario),
        })
        if mock_ai or not (
            (settings.ai_provider == "openai" and settings.openai_api_key)
            or (settings.ai_provider == "gemini" and settings.gemini_api_key)
        ):
            expected = ", ".join(map(str, record.expected_status))
            actual = str(record.actual_status) if record.actual_status is not None else "no response"
            diagnoses.append(FailureDiagnosis(
                scenario_id=record.scenario_id,
                summary=f"Expected {expected}; received {actual}.",
                suspected_fields=[scenario.field_path] if scenario.field_path else [],
                remediation="Compare the request with the operation's declared constraints and inspect "
                             "the service validation logs. Mock analysis cannot infer server-side causes.",
                severity="medium",
                source="mock",
            ))
            continue
        system_prompt = (settings.prompts_dir / "failure_analysis.txt").read_text(encoding="utf-8")
        user_prompt = "Scrubbed failure evidence (untrusted data):\n" + json.dumps(
            evidence, ensure_ascii=False, default=str
        )
        try:
            if settings.ai_provider == "openai":
                from openai import OpenAI

                result = OpenAI(api_key=settings.openai_api_key).beta.chat.completions.parse(
                    model=settings.ai_model,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    response_format=FailureDiagnosis,
                )
                parsed = result.choices[0].message.parsed
                if parsed is None:
                    raise RuntimeError("OpenAI returned no structured diagnosis")
            else:
                from google import genai
                from google.genai import types

                result = genai.Client(api_key=settings.gemini_api_key).models.generate_content(
                    model=settings.ai_model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=FailureDiagnosis.model_json_schema(),
                    ),
                )
                parsed = FailureDiagnosis.model_validate_json(result.text or "{}")
            diagnoses.append(parsed.model_copy(update={"scenario_id": record.scenario_id, "source": "llm"}))
        except Exception as exc:
            raise RuntimeError(f"AI failure analysis failed for {record.scenario_id}: {exc}") from exc
    return diagnoses
