"""
Centralised config. Reads from env vars with sane defaults for local dev.

In prod you'd wire this into Vault / SSM Parameter Store, but for a POC
env vars are fine — just don't commit .env files.
"""

import os


# -- LLM provider --
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "anthropic")  # anthropic | openai | mock
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
MODEL_NAME = os.getenv("MODEL_NAME", "claude-sonnet-4-5")

# -- Pipeline tuning --
ANALYST_MAX_RETRIES = int(os.getenv("ANALYST_MAX_RETRIES", "2"))
ANALYST_TEMPERATURE = float(os.getenv("ANALYST_TEMPERATURE", "0.1"))
REPORTER_TEMPERATURE = float(os.getenv("REPORTER_TEMPERATURE", "0.3"))

# -- Observability --
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
TRACE_EXPORT_ENDPOINT = os.getenv("TRACE_EXPORT_ENDPOINT", "")  # e.g. LangSmith URL

# -- Evaluation thresholds --
GROUNDEDNESS_THRESHOLD = float(os.getenv("GROUNDEDNESS_THRESHOLD", "0.7"))
RELEVANCE_THRESHOLD = float(os.getenv("RELEVANCE_THRESHOLD", "0.6"))
