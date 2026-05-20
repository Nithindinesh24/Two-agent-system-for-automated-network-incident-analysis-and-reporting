"""
Lightweight observability layer.

In prod you'd ship spans to Jaeger/Datadog/LangSmith via OTLP.
Here we use structured JSON logging with trace/span IDs so the
output is already parseable by any log aggregator.

Design choice: no external deps. stdlib logging + a thin Span
context manager is enough for a POC. Upgrading to OpenTelemetry
later is a matter of swapping the Span implementation — the call
sites stay the same.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Generator

import config

# -- Structured JSON formatter --

class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # merge any extras we attached
        for key in ("trace_id", "span_id", "span_name", "duration_ms", "node", "error"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val
        return json.dumps(payload)


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(_JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(getattr(logging, config.LOG_LEVEL.upper(), logging.INFO))
    return logger


# -- Span tracking --

@dataclass
class SpanRecord:
    """Immutable record of a completed span — kept for post-run analysis."""
    trace_id: str
    span_id: str
    name: str
    start: float
    end: float
    duration_ms: float
    metadata: dict = field(default_factory=dict)
    error: str | None = None


# module-level store so the eval harness can inspect spans after a run
_span_log: list[SpanRecord] = []


def get_span_log() -> list[SpanRecord]:
    return list(_span_log)


def clear_span_log() -> None:
    _span_log.clear()


@contextmanager
def trace_span(
    name: str,
    trace_id: str,
    logger: logging.Logger | None = None,
    **extra: Any,
) -> Generator[dict, None, None]:
    """
    Lightweight span context manager.

    Usage:
        with trace_span("analyst.analyze", trace_id=state.trace_id, logger=log) as ctx:
            ctx["root_cause"] = "bad line card"
            ...  # do work
    """
    span_id = uuid.uuid4().hex[:8]
    ctx: dict[str, Any] = {"span_id": span_id, "trace_id": trace_id}
    log = logger or get_logger("trace")
    start = time.monotonic()

    log.info(
        f"span.start: {name}",
        extra={"trace_id": trace_id, "span_id": span_id, "span_name": name, **extra},
    )

    error_msg = None
    try:
        yield ctx
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
        log.error(
            f"span.error: {name}",
            extra={"trace_id": trace_id, "span_id": span_id, "span_name": name, "error": error_msg},
        )
        raise
    finally:
        elapsed = (time.monotonic() - start) * 1000
        record = SpanRecord(
            trace_id=trace_id,
            span_id=span_id,
            name=name,
            start=start,
            end=time.monotonic(),
            duration_ms=round(elapsed, 2),
            metadata=dict(extra),
            error=error_msg,
        )
        _span_log.append(record)
        log.info(
            f"span.end: {name}",
            extra={
                "trace_id": trace_id,
                "span_id": span_id,
                "span_name": name,
                "duration_ms": round(elapsed, 2),
            },
        )
