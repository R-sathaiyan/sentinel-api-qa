"""Configuration and shared logging setup."""

from __future__ import annotations

import logging
import json
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from src.security_guard import scrub

ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = scrub(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


@dataclass(frozen=True)
class Settings:
    root_dir: Path = ROOT_DIR
    runs_dir: Path = ROOT_DIR / "runs"
    templates_dir: Path = ROOT_DIR / "templates"
    prompts_dir: Path = ROOT_DIR / "prompts"
    generated_tests_dir: Path = ROOT_DIR / "generated_tests"
    logs_dir: Path = ROOT_DIR / "logs"
    request_timeout: float = float(os.getenv("REQUEST_TIMEOUT", "10"))
    ai_provider: str = os.getenv("AI_PROVIDER", "openai").lower()
    ai_model: str = os.getenv("AI_MODEL", "gpt-4o-mini")
    openai_api_key: str | None = os.getenv("OPENAI_API_KEY")
    gemini_api_key: str | None = os.getenv("GEMINI_API_KEY")
    max_scenarios_per_operation: int = int(os.getenv("MAX_SCENARIOS_PER_OPERATION", "100"))


def configure_logging(log_dir: Path | None = None) -> logging.Logger:
    """Configure console and rotating-by-run structured JSON-lines logging."""
    directory = log_dir or Settings().logs_dir
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ai_api_test_generator")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    formatter = JsonLogFormatter()
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    file_handler = logging.FileHandler(directory / "application.log", encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(console)
    logger.addHandler(file_handler)
    return logger


settings = Settings()
logger = configure_logging()
