"""Command-line entry point for AI API Test Generator."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from src.config import logger, settings
from src.pipeline import run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate and safely execute OpenAPI contract tests.")
    parser.add_argument("--spec", required=True, help="OpenAPI/Swagger JSON or YAML spec path.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000",
                        help="Loopback API base URL; remote hosts are rejected by design.")
    parser.add_argument("--auth-token", default=os.getenv("API_TEST_AUTH_TOKEN", ""),
                        help="Optional bearer token; prefer API_TEST_AUTH_TOKEN environment variable.")
    parser.add_argument("--mock-ai", action="store_true", help="Use deterministic offline AI mock cases.")
    parser.add_argument("--no-llm", action="store_true", help="Generate deterministic cases only.")
    parser.add_argument("--generate-only", action="store_true", help="Compile and report without executing.")
    parser.add_argument("--previous-spec", "--diff-spec", dest="previous_spec",
                        help="Prior spec for added/modified-operation diffing.")
    parser.add_argument("--safe-mode", action="store_true", default=True,
                        help="Skip POST/PUT/PATCH/DELETE (default behavior).")
    parser.add_argument("--allow-mutations", action="store_true",
                        help="Explicitly execute mutation cases against the loopback API.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_pipeline(
            Path(args.spec), base_url=args.base_url, auth_token=args.auth_token,
            mock_ai=args.mock_ai, generate_only=args.generate_only,
            previous_spec=Path(args.previous_spec) if args.previous_spec else None,
            safe_mode=args.safe_mode, allow_mutations=args.allow_mutations,
            include_llm=not args.no_llm,
        )
    except Exception as exc:
        logger.exception("Pipeline failed: %s", exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    report = result["report"]
    print(f"Run {result['run_id']} saved to {result['run_dir']}")
    print(f"Scenarios: {len(result['scenarios'])}; executed: {report.total}; "
          f"passed: {report.passed}; failed: {report.failed}; skipped: {report.skipped}")
    print(f"Generated suite: {settings.generated_tests_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
