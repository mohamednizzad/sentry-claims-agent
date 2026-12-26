"""Settings, read from environment variables or from a .env file in the project folder.

Keys (Sentry DSN, Gemini API key) are never written in code. Put them in .env yourself.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
RESULTS_DIR = ROOT / "results"

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except ImportError:  # python-dotenv is in requirements.txt, but don't fail without it
    pass


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    sentry_dsn: str | None
    llm_provider: str          # "gemini", "openai_compat" (Ollama and others) or "scripted" (offline test)
    llm_model: str
    gemini_api_key: str | None
    gemini_base_url: str | None  # leave unset; only for tests against a local fake server
    openai_base_url: str
    openai_api_key: str
    min_interval_s: float      # pause between model calls, to stay inside free-tier rate limits
    price_in_per_m: float      # USD per 1M input tokens, for the cost column (0 = not set)
    price_out_per_m: float
    max_steps: int


def load_settings() -> Settings:
    provider = os.environ.get("LLM_PROVIDER", "gemini").strip().lower()
    default_model = {
        "gemini": "gemini-3.5-flash-lite",
        "openai_compat": "qwen3:8b",
        "scripted": "offline-scripted",
    }.get(provider, "gemini-3.5-flash-lite")
    return Settings(
        sentry_dsn=os.environ.get("SENTRY_DSN") or None,
        llm_provider=provider,
        llm_model=os.environ.get("LLM_MODEL", default_model),
        gemini_api_key=os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"),
        gemini_base_url=os.environ.get("GEMINI_BASE_URL") or None,
        openai_base_url=os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1"),
        openai_api_key=os.environ.get("OPENAI_API_KEY", "ollama"),
        min_interval_s=_float("LLM_MIN_INTERVAL_S", 4.5 if provider == "gemini" else 0.0),
        price_in_per_m=_float("PRICE_INPUT_PER_M", 0.0),
        price_out_per_m=_float("PRICE_OUTPUT_PER_M", 0.0),
        max_steps=int(os.environ.get("AGENT_MAX_STEPS", "10")),
    )
