"""Five-page Streamlit dashboard for the API test generation pipeline."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import streamlit as st

from src.code_generator import generate_pytest_suite
from src.config import settings
from src.models import ApiSpec
from src.models import TestScenario
from src.openapi_parser import changed_operation_ids, parse_openapi
from src.pipeline import run_pipeline
from src.scenario_generator import generate_scenarios

st.set_page_config(page_title="AI API Test Generator", page_icon="🧪", layout="wide")
st.title("AI API Test Generator")
pages = [
    "1 · Upload & Inspect", "2 · Generate & Review", "3 · Configure & Run",
    "4 · Analytics & AI Triage", "5 · Export & Download",
]
page = st.sidebar.radio("Workflow", pages)

if "latest_run" not in st.session_state:
    st.session_state.latest_run = None


def _uploaded_spec(upload: Any) -> str:
    content = upload.getvalue().decode("utf-8")
    parse_openapi(content)
    return content


def _current_spec() -> ApiSpec | None:
    if "spec_document" not in st.session_state:
        return None
    return parse_openapi(st.session_state.spec_document)


if page == pages[0]:
    st.header("Upload and inspect an OpenAPI contract")
    uploaded = st.file_uploader("OpenAPI 3.x / Swagger 2.0 JSON or YAML", type=["json", "yaml", "yml"])
    previous = st.file_uploader("Optional prior spec for diff", type=["json", "yaml", "yml"], key="prior")
    if previous is not None:
        st.session_state.previous_spec_document = previous.getvalue().decode("utf-8")
    if uploaded is not None:
        try:
            st.session_state.spec_document = _uploaded_spec(uploaded)
            current = _current_spec()
            st.success(f"Loaded {current.title} {current.version}")
        except Exception as exc:
            st.error(f"Could not parse specification: {exc}")
    spec = _current_spec()
    if spec:
        st.subheader("Operations")
        st.dataframe([{"method": op.method, "path": op.path, "operationId": op.operation_id,
                       "parameters": len(op.parameters)} for op in spec.operations],
                     use_container_width=True)
        st.subheader("Schemas and security")
        left, right = st.columns(2)
        left.json(spec.schemas)
        right.json(spec.security_schemes)
        if previous is not None:
            try:
                old_spec = parse_openapi(previous.getvalue().decode("utf-8"))
                changed = changed_operation_ids(old_spec, spec)
                st.info(f"{len(changed)} added or changed operations: {', '.join(sorted(changed)) or 'none'}")
            except Exception as exc:
                st.error(f"Could not diff prior specification: {exc}")

elif page == pages[1]:
    st.header("Generate and review scenarios")
    spec = _current_spec()
    if not spec:
        st.info("Upload a contract on page 1 first.")
    else:
        use_mock_ai = st.checkbox("Use offline mock AI", value=True)
        if st.button("Generate deterministic + AI scenarios"):
            try:
                st.session_state.scenarios = [
                    item.model_dump(mode="json") for item in generate_scenarios(spec, mock_ai=use_mock_ai)
                ]
            except Exception as exc:
                st.error(f"Scenario generation failed: {exc}")
        scenarios = st.session_state.get("scenarios", [])
        if scenarios:
            category = st.multiselect("Category", sorted({item["category"] for item in scenarios}))
            operation = st.selectbox("Endpoint", ["All"] + sorted({item["operation_id"] for item in scenarios}))
            filtered = [item for item in scenarios
                        if (not category or item["category"] in category)
                        and (operation == "All" or item["operation_id"] == operation)]
            st.caption(f"{len(filtered)} scenarios shown / {len(scenarios)} total")
            st.dataframe([{"id": item["scenario_id"], "method": item["method"], "path": item["path"],
                           "category": item["category"], "expected": item["expected_status"]}
                          for item in filtered], use_container_width=True)
            selected = st.selectbox("Inspect scenario", [item["scenario_id"] for item in filtered])
            st.json(next(item for item in filtered if item["scenario_id"] == selected))
            if st.button("Compile reviewed scenarios"):
                try:
                    compiled = generate_pytest_suite(
                        [TestScenario.model_validate(item) for item in filtered]
                    )
                    st.success(f"Compiled {len(compiled) - 1} test modules into {settings.generated_tests_dir}")
                except Exception as exc:
                    st.error(f"Code generation failed: {exc}")
            st.download_button("Download scenario JSON", json.dumps(filtered, indent=2),
                               file_name="scenarios.json", mime="application/json")

elif page == pages[2]:
    st.header("Configure and run tests")
    spec = _current_spec()
    if not spec:
        st.info("Upload a contract on page 1 first.")
    else:
        base_url = st.text_input("Loopback API Base URL", "http://127.0.0.1:8000")
        token = st.text_input("Bearer token (memory only)", type="password")
        safe_mode = st.toggle("Safe mode (skip mutations)", value=True)
        mock_ai = st.toggle("Offline mock AI", value=True)
        if st.button("Run pipeline", type="primary"):
            try:
                log_lines: list[str] = []
                log_panel = st.empty()

                def show_log(line: str) -> None:
                    log_lines.append(line)
                    log_panel.code("\n".join(log_lines[-50:]))

                with st.spinner("Generating suite and executing against loopback..."):
                    result = run_pipeline(
                        st.session_state.spec_document, base_url=base_url, auth_token=token,
                        mock_ai=mock_ai, safe_mode=safe_mode, allow_mutations=not safe_mode,
                        previous_spec=st.session_state.get("previous_spec_document"),
                        log_callback=show_log,
                    )
                st.session_state.latest_run = str(result["run_dir"])
                st.success(f"Completed run {result['run_id']}")
                st.write(f"Executed {result['report'].total} scenarios; "
                         f"{result['report'].failed} failed.")
                st.code("\n".join(f"{r.status}: {r.scenario_id}" for r in result["records"]))
            except Exception as exc:
                st.error(f"Execution failed: {exc}")

elif page == pages[3]:
    st.header("Analytics and AI failure analysis")
    run_dir_value = st.session_state.get("latest_run")
    if not run_dir_value:
        st.info("Run tests on page 3 to view analytics.")
    else:
        run_dir = Path(run_dir_value)
        report_path = run_dir / "report.json"
        if report_path.exists():
            report = json.loads(report_path.read_text(encoding="utf-8"))
            columns = st.columns(4)
            for column, label, value in zip(columns, ["Total", "Passed", "Failed", "Skipped"],
                                            [report["total"], report["passed"], report["failed"], report["skipped"]]):
                column.metric(label, value)
            st.subheader("Coverage")
            st.json({"endpoint": report["endpoint_coverage"],
                     "status codes": report["status_code_coverage"],
                     "schema properties": report["schema_property_coverage"],
                     "categories": report["category_distribution"]})
            chart_left, chart_right = st.columns(2)
            chart_left.caption("Tests by category")
            chart_left.bar_chart(report["category_distribution"])
            chart_right.caption("Observed response classes")
            chart_right.bar_chart(report["status_code_coverage"])
            analyses = json.loads((run_dir / "ai_analysis.json").read_text(encoding="utf-8"))
            for item in analyses:
                with st.expander(f"{item['severity'].upper()} · {item['scenario_id']}"):
                    st.write(item["summary"])
                    st.write("Suspected fields:", ", ".join(item["suspected_fields"]) or "Not identified")
                    st.write(item["remediation"])
        else:
            st.warning("Report artifacts are unavailable.")

elif page == pages[4]:
    st.header("Export and download center")
    run_dir_value = st.session_state.get("latest_run")
    if not run_dir_value:
        st.info("Generate a suite or run the pipeline first.")
    else:
        run_dir = Path(run_dir_value)
        suite_dir = run_dir / "generated_tests"
        suite_buffer = io.BytesIO()
        with zipfile.ZipFile(suite_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in suite_dir.glob("*.py"):
                archive.write(path, path.name)
        st.download_button("Download generated Pytest suite", suite_buffer.getvalue(),
                           file_name="generated_tests.zip", mime="application/zip")
        for filename, label, mime in [
            ("report.html", "HTML report", "text/html"),
            ("report.json", "JSON report", "application/json"),
        ]:
            target = run_dir / filename
            if target.exists():
                st.download_button(f"Download {label}", target.read_bytes(),
                                   file_name=filename, mime=mime)
        allure_buffer = io.BytesIO()
        with zipfile.ZipFile(allure_buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in (run_dir / "allure-results").glob("*.json"):
                archive.write(path, f"allure-results/{path.name}")
        st.download_button("Download Allure results ZIP", allure_buffer.getvalue(),
                           file_name="allure-results.zip", mime="application/zip")
