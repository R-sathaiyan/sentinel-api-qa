"""Jinja-based deterministic Pytest suite compiler."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from src.config import settings
from src.models import TestScenario


def _module_name(operation_id: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9_]+", "_", operation_id).strip("_").lower()
    return value if value and not value[0].isdigit() else f"operation_{value}"


def _atomic_write(path: Path, content: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def generate_pytest_suite(
    scenarios: Iterable[TestScenario], output_dir: Path | None = None,
    *, timeout: float | None = None,
) -> list[Path]:
    """Render a standalone, parameterized suite and its shared fixtures."""
    scenario_list = list(scenarios)
    destination = output_dir or settings.generated_tests_dir
    destination.mkdir(parents=True, exist_ok=True)
    environment = Environment(
        loader=FileSystemLoader(str(settings.templates_dir)),
        autoescape=False,
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )
    conftest = environment.get_template("conftest.py.j2").render()
    grouped: dict[str, list[TestScenario]] = {}
    for scenario in scenario_list:
        grouped.setdefault(scenario.operation_id, []).append(scenario)
    module_owners: dict[str, str] = {}
    for operation_id in grouped:
        module = f"test_{_module_name(operation_id)}.py"
        if module in module_owners and module_owners[module] != operation_id:
            raise ValueError(f"Operation IDs collide on generated module name {module!r}")
        module_owners[module] = operation_id
    test_names = set(module_owners)
    manifest_path = destination / ".suite_manifest.json"
    if manifest_path.exists():
        try:
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Unable to read generated-suite manifest: {exc}") from exc
        if not isinstance(previous, list) or any(
            not isinstance(name, str) or Path(name).name != name or not name.startswith("test_")
            or not name.endswith(".py") for name in previous
        ):
            raise RuntimeError("Generated-suite manifest contains invalid file names")
        for stale_name in set(previous) - test_names:
            stale_path = destination / stale_name
            if stale_path.is_file():
                stale_path.unlink()
    _atomic_write(destination / "conftest.py", conftest)
    _atomic_write(manifest_path, json.dumps(sorted(test_names), indent=2))
    paths: list[Path] = [destination / "conftest.py"]
    template = environment.get_template("test_suite.py.j2")
    for operation_id, cases in grouped.items():
        target = destination / f"test_{_module_name(operation_id)}.py"
        payload = json.dumps([case.model_dump(mode="json") for case in cases],
                             ensure_ascii=False, separators=(",", ":"), default=str)
        _atomic_write(target, template.render(
            operation_id=operation_id,
            scenarios_json=payload,
            timeout=timeout or settings.request_timeout,
        ))
        paths.append(target)
    return paths
