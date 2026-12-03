"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    # "offline" runs a deterministic, rule-based model so the whole pipeline works
    # without cloud credentials. "anthropic" calls the Claude API (ANTHROPIC_API_KEY),
    # "bedrock" calls Claude on AWS Bedrock through the Converse API, and "openai",
    # "xai" and "google" call GPT, Grok and Gemini with their own keys.
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "offline"))
    bedrock_model_id: str = field(
        default_factory=lambda: os.getenv(
            "BEDROCK_MODEL_ID", "us.anthropic.claude-sonnet-5-5"
        )
    )
    # Optional second provider. If the first one fails, the run switches to this one.
    llm_fallback: str = field(default_factory=lambda: os.getenv("LLM_FALLBACK", ""))
    anthropic_model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"))
    # Other providers, each with its own key (OPENAI_API_KEY, XAI_API_KEY, GEMINI_API_KEY).
    openai_model: str = field(default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-6.2-sol"))
    xai_model: str = field(default_factory=lambda: os.getenv("XAI_MODEL", "grok-4.7"))
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.8-flash"))
    aws_region: str = field(default_factory=lambda: os.getenv("AWS_REGION", "us-east-1"))
    # Per-run limits on model use, so a loop or a huge diff can't run up a bill. 0 turns a limit off.
    max_model_calls: int = field(default_factory=lambda: int(os.getenv("MAX_MODEL_CALLS", "40")))
    max_input_chars: int = field(default_factory=lambda: int(os.getenv("MAX_INPUT_CHARS", "400000")))
    max_test_attempts: int = field(default_factory=lambda: int(os.getenv("MAX_TEST_ATTEMPTS", "3")))
    max_test_files: int = field(default_factory=lambda: int(os.getenv("MAX_TEST_FILES", "3")))
    test_timeout_s: int = field(default_factory=lambda: int(os.getenv("TEST_TIMEOUT_S", "60")))
    runs_dir: Path = field(default_factory=lambda: Path(os.getenv("RUNS_DIR", "runs")).resolve())


def get_settings() -> Settings:
    return Settings()
