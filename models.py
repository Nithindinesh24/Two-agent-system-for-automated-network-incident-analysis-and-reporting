"""
Domain models for the NOC incident triage pipeline.

Kept deliberately thin — these are data contracts between agents,
not ORM models. If you need persistence, wrap them in a repo layer.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class ErrorType(str, Enum):
    LATENCY = "high_latency"
    PACKET_LOSS = "packet_loss"
    BGP_FLAP = "bgp_flap"
    LINK_DOWN = "link_down"
    CPU_SPIKE = "cpu_spike"
    MEMORY_EXHAUSTION = "memory_exhaustion"


class NetworkError(BaseModel):
    """Single error event as returned by the monitoring tool."""

    device_id: str
    device_type: str  # router, switch, firewall
    error_type: ErrorType
    value: float  # e.g. latency in ms, loss %, cpu %
    threshold: float
    region: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict = Field(default_factory=dict)


class ToolResponse(BaseModel):
    """Wrapper for what the simulated tool hands back."""

    request_id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    errors: list[NetworkError] = Field(default_factory=list)
    healthy_devices: int = 0
    total_devices: int = 0


class RootCauseAnalysis(BaseModel):
    """Structured output from the Analyst agent."""

    incident_id: str = Field(default_factory=lambda: f"INC-{uuid.uuid4().hex[:6].upper()}")
    root_cause: str
    affected_device_id: str
    affected_device_type: str
    error_type: ErrorType
    severity: Severity
    blast_radius: list[str] = Field(default_factory=list)  # downstream affected devices
    evidence: list[str] = Field(default_factory=list)  # log lines / data points
    recommended_action: str
    confidence: float = Field(ge=0.0, le=1.0)
    raw_error_count: int = 0
    analysis_timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class IncidentReport(BaseModel):
    """Final formatted report from the Reporter agent."""

    incident_id: str
    title: str
    executive_summary: str
    root_cause_detail: str
    affected_device_id: str
    severity: Severity
    timeline: list[str] = Field(default_factory=list)
    mitigation_steps: list[str] = Field(default_factory=list)
    stakeholder_notes: str = ""
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    analyst_confidence: float = 0.0


class PipelineState(BaseModel):
    """
    Shared state that flows through the LangGraph.
    Each node reads what it needs and writes its output here.
    """

    # inputs
    tool_response: Optional[ToolResponse] = None

    # intermediate
    analysis: Optional[RootCauseAnalysis] = None

    # outputs
    report: Optional[IncidentReport] = None

    # control flow
    error: Optional[str] = None
    retry_count: int = 0
    max_retries: int = 2
    trace_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
