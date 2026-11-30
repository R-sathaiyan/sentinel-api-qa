"""Safe generated-suite execution and JUnit telemetry extraction."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from src.models import ExecutionRecord, TestScenario
from src.security_guard import scrub


class ExecutionError(RuntimeError):
    """Raised when the generated test runner cannot produce valid results."""


def validate_execution_target(base_url: str) -> str:
    """Restrict automated network calls to loopback targets."""
    parsed = urlparse(base_url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("base_url must be an absolute http(s) URL")
    host = parsed.hostname.lower()
    if host != "localhost":
        import ipaddress

        try:
            is_local = ipaddress.ip_address(host).is_loopback
        except ValueError as exc:
            raise ValueError("Automated execution is limited to localhost/loopback targets") from exc
        if not is_local:
            raise ValueError("Automated execution is limited to localhost/loopback targets")
    return base_url.rstrip("/")


def _records_from_junit(path: Path, scenarios: list[TestScenario], base_url: str) -> list[ExecutionRecord]:
    by_id = {scenario.scenario_id: scenario for scenario in scenarios}
    if not path.exists():
        raise ExecutionError("Pytest did not create its JUnit report")
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ExecutionError(f"Unable to parse Pytest JUnit output: {exc}") from exc
    records: list[ExecutionRecord] = []
    for case in root.iter("testcase"):
        telemetry: dict = {}
        for prop in case.findall("./properties/property"):
            if prop.get("name") == "api_telemetry":
                try:
                    telemetry = json.loads(prop.get("value", "{}"))
                except json.JSONDecodeError:
                    telemetry = {}
        scenario_id = telemetry.get("scenario_id")
        if not scenario_id:
            # Pytest node IDs include the generated scenario ID after parametrization.
            scenario_id = next((key for key in by_id if key in case.get("name", "")), "unknown")
        scenario = by_id.get(scenario_id)
        if scenario is None:
            continue
        skipped = case.find("skipped") is not None
        failed = case.find("failure") is not None or case.find("error") is not None
        response = telemetry.get("response", {})
        records.append(ExecutionRecord(
            scenario_id=scenario_id,
            status="skipped" if skipped else ("failed" if failed else "passed"),
            method=scenario.method,
            url=telemetry.get("url", base_url + scenario.path),
            expected_status=scenario.expected_status,
            actual_status=response.get("status_code"),
            duration_ms=float(telemetry.get("duration_ms", float(case.get("time", 0)) * 1000)),
            request=scrub(telemetry.get("request", {})),
            response=scrub(response),
            error=(case.findtext("failure") or case.findtext("error")) if failed else None,
        ))
    return records


def execute_pytest_suite(
    scenarios: list[TestScenario], test_dir: Path, base_url: str, *,
    auth_token: str = "", safe_mode: bool = True, allow_mutations: bool = False,
    timeout_seconds: int = 1800, log_callback: Callable[[str], None] | None = None,
) -> tuple[list[ExecutionRecord], int]:
    """Execute generated tests as a child process and return scrubbed telemetry."""
    target = validate_execution_target(base_url)
    test_files = sorted(test_dir.glob("test_*.py"))
    if not test_files:
        raise ExecutionError(f"No generated test modules found in {test_dir}")
    junit_path = test_dir / f"junit-{uuid.uuid4().hex}.xml"
    command = [sys.executable, "-m", "pytest", "-v", "-s", "--junitxml", str(junit_path)]
    if safe_mode and not allow_mutations:
        command.append("--safe-mode")
    if allow_mutations:
        command.append("--allow-mutations")
    command.extend(str(path) for path in test_files)
    env = os.environ.copy()
    env["API_TEST_BASE_URL"] = target
    env["API_TEST_AUTH_TOKEN"] = auth_token
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    started = time.monotonic()
    process = subprocess.Popen(
        command, cwd=test_dir, env=env, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, bufsize=1, encoding="utf-8", errors="replace",
    )
    output_queue: queue.Queue[str | None] = queue.Queue()
    output_lines: list[str] = []

    def collect_output() -> None:
        if process.stdout is not None:
            for output_line in process.stdout:
                output_queue.put(output_line)
        output_queue.put(None)

    reader = threading.Thread(target=collect_output, daemon=True)
    reader.start()
    try:
        deadline = started + timeout_seconds
        finished_output = False
        while not finished_output:
            if time.monotonic() >= deadline:
                raise ExecutionError(f"Pytest execution exceeded {timeout_seconds} seconds")
            try:
                line = output_queue.get(timeout=min(0.1, max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                if process.poll() is not None and not reader.is_alive():
                    break
                continue
            if line is None:
                finished_output = True
                continue
            safe_line = str(scrub(line.rstrip("\r\n")))
            output_lines.append(safe_line)
            if log_callback is not None:
                log_callback(safe_line)
        return_code = process.wait(timeout=5)
    except (ExecutionError, subprocess.TimeoutExpired):
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        try:
            junit_path.unlink()
        except OSError:
            pass
        raise
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()
    try:
        records = _records_from_junit(junit_path, scenarios, target)
    finally:
        try:
            junit_path.unlink()
        except OSError:
            pass
    output = "\n".join(output_lines)
    if return_code not in {0, 1, 5}:
        raise ExecutionError(f"Pytest runner failed ({return_code}): {output[-4000:]}")
    # Missing records indicate setup/import errors rather than a passing empty run.
    if not records and scenarios:
        raise ExecutionError(
            "Pytest collected no scenario records. " + output[-2000:]
        )
    return records, int((time.monotonic() - started) * 1000)
