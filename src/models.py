"""Validated data contracts used between pipeline stages."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Parameter(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str
    in_: str = Field(alias="in")
    required: bool = False
    schema_: dict[str, Any] = Field(default_factory=dict, alias="schema")


class Operation(BaseModel):
    model_config = ConfigDict(extra="allow")
    operation_id: str
    method: str
    path: str
    summary: str = ""
    parameters: list[Parameter] = Field(default_factory=list)
    request_body: dict[str, Any] | None = None
    responses: dict[str, Any] = Field(default_factory=dict)
    security: list[dict[str, Any]] = Field(default_factory=list)


class ApiSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    title: str
    version: str
    source_format: str
    servers: list[str] = Field(default_factory=list)
    operations: list[Operation]
    schemas: dict[str, Any] = Field(default_factory=dict)
    security_schemes: dict[str, Any] = Field(default_factory=dict)


class ScenarioStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str
    path: str
    body: Any = None
    expected_status: list[int]
    path_from_previous: dict[str, str] = Field(default_factory=dict)
    compare_fields: list[str] = Field(default_factory=list)
    response_schema: dict[str, Any] | None = None

    @field_validator("method")
    @classmethod
    def normalize_method(cls, value: str) -> str:
        return value.upper()

    @field_validator("expected_status")
    @classmethod
    def status_codes_are_valid(cls, value: list[int]) -> list[int]:
        if not value or any(code < 100 or code > 599 for code in value):
            raise ValueError("expected_status must contain HTTP status codes")
        return value


class TestScenario(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid")
    scenario_id: str = Field(min_length=1, max_length=160)
    operation_id: str
    method: str
    path: str
    category: Literal[
        "positive", "boundary", "negative", "security", "contract", "business"
    ]
    description: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)
    request_body: Any = None
    send_null_body: bool = False
    headers: dict[str, str] = Field(default_factory=dict)
    expected_status: list[int] = Field(default_factory=lambda: [200])
    expected_failure: bool = False
    destructive: bool = False
    source: Literal["deterministic", "llm", "mock"] = "deterministic"
    field_path: str | None = None
    response_schema: dict[str, Any] | None = None
    steps: list[ScenarioStep] = Field(default_factory=list)

    @field_validator("method")
    @classmethod
    def normalize_method(cls, value: str) -> str:
        return value.upper()

    @field_validator("expected_status")
    @classmethod
    def status_codes_are_valid(cls, value: list[int]) -> list[int]:
        if not value or any(code < 100 or code > 599 for code in value):
            raise ValueError("expected_status must contain HTTP status codes")
        return value


class ScenarioBatch(BaseModel):
    scenarios: list[TestScenario]


class FailureDiagnosis(BaseModel):
    scenario_id: str
    summary: str
    suspected_fields: list[str] = Field(default_factory=list)
    remediation: str
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    source: Literal["llm", "mock"] = "mock"


class ExecutionRecord(BaseModel):
    scenario_id: str
    status: Literal["passed", "failed", "skipped", "error"]
    method: str
    url: str
    expected_status: list[int]
    actual_status: int | None = None
    duration_ms: float = 0
    request: dict[str, Any] = Field(default_factory=dict)
    response: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class RunReport(BaseModel):
    run_id: str
    base_url: str
    total: int
    passed: int
    failed: int
    skipped: int
    errors: int
    endpoint_coverage: dict[str, Any]
    status_code_coverage: dict[str, int]
    schema_property_coverage: dict[str, Any]
    category_distribution: dict[str, int]
    records: list[ExecutionRecord]
