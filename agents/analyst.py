"""
Analyst Agent — the "data cruncher" in the pipeline.

Responsibilities:
  1. Call the monitoring tool to fetch current network errors
  2. Correlate errors across devices (basic topology-aware analysis)
  3. Identify the most likely root cause device + error type
  4. Produce a structured RootCauseAnalysis

Design note:
  This agent does NOT call an LLM for the analysis itself — it uses
  deterministic heuristics. In a real system you might use an LLM for
  ambiguous cases, but for NOC triage the failure modes are well-known
  and you want deterministic, auditable reasoning. The LLM is used only
  to generate a human-readable root cause summary from the structured data.

  If config.LLM_PROVIDER == "mock", we skip the LLM call entirely and
  template the summary. This lets the pipeline run in CI without API keys.
"""

from __future__ import annotations

import json
from collections import Counter

import config
from models import (
    ErrorType,
    NetworkError,
    PipelineState,
    RootCauseAnalysis,
    Severity,
    ToolResponse,
)
from observability import get_logger, trace_span
from tools import TOPOLOGY, fetch_network_errors

log = get_logger("agent.analyst")


# -- Severity mapping (opinionated, but defensible) --
_SEVERITY_MAP: dict[ErrorType, Severity] = {
    ErrorType.LINK_DOWN: Severity.CRITICAL,
    ErrorType.BGP_FLAP: Severity.CRITICAL,
    ErrorType.MEMORY_EXHAUSTION: Severity.HIGH,
    ErrorType.PACKET_LOSS: Severity.HIGH,
    ErrorType.LATENCY: Severity.MEDIUM,
    ErrorType.CPU_SPIKE: Severity.MEDIUM,
}


def _find_root_device(errors: list[NetworkError]) -> NetworkError:
    """
    Heuristic: the root cause is the device that appears earliest in the
    timeline AND is highest in the topology (routers > switches > firewalls).

    This is a simplification — real RCA would use graph traversal with
    temporal correlation. Good enough for a POC.
    """
    tier = {"router": 0, "switch": 1, "firewall": 2}
    sorted_errors = sorted(
        errors,
        key=lambda e: (tier.get(e.device_type, 99), e.timestamp),
    )
    return sorted_errors[0]


def _compute_blast_radius(root_device_id: str) -> list[str]:
    """Walk downstream from the root device to find affected nodes."""
    affected: list[str] = []
    queue = TOPOLOGY.get(root_device_id, {}).get("downstream", [])
    visited = set()
    while queue:
        node = queue.pop(0)
        if node in visited:
            continue
        visited.add(node)
        affected.append(node)
        queue.extend(TOPOLOGY.get(node, {}).get("downstream", []))
    return affected


def _build_evidence(errors: list[NetworkError]) -> list[str]:
    """Format error data into human-readable evidence lines."""
    lines = []
    for e in sorted(errors, key=lambda x: x.timestamp):
        ts = e.timestamp.strftime("%H:%M:%S UTC")
        lines.append(
            f"[{ts}] {e.device_id} ({e.device_type}): "
            f"{e.error_type.value} = {e.value} (threshold: {e.threshold})"
        )
    return lines


def _generate_summary_mock(root_error: NetworkError, blast_radius: list[str]) -> tuple[str, str]:
    """Template-based summary — no LLM needed. Used in mock mode and as fallback."""
    root_cause = (
        f"{root_error.error_type.value.replace('_', ' ').title()} detected on "
        f"{root_error.device_id} ({root_error.device_type}). "
        f"Measured value: {root_error.value} exceeds threshold of {root_error.threshold}."
    )
    meta_parts = [f"{k}={v}" for k, v in root_error.metadata.items()]
    if meta_parts:
        root_cause += f" Context: {', '.join(meta_parts)}."

    action = f"Investigate {root_error.device_id}"
    if root_error.error_type == ErrorType.LATENCY:
        action += " — check interface counters and line card health"
    elif root_error.error_type == ErrorType.BGP_FLAP:
        action += " — verify BGP peer configuration and circuit stability"
    elif root_error.error_type == ErrorType.MEMORY_EXHAUSTION:
        action += " — review connection table limits and consider emergency flush"
    else:
        action += " — review device logs and interface status"

    return root_cause, action


def _generate_summary_llm(
    root_error: NetworkError,
    errors: list[NetworkError],
    blast_radius: list[str],
    trace_id: str,
) -> tuple[str, str]:
    """
    Use an LLM to produce a more nuanced root cause narrative.
    Falls back to mock if the API call fails (fail-fast, degrade gracefully).
    """
    try:
        if config.LLM_PROVIDER == "anthropic":
            import anthropic

            client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
            prompt = _build_analyst_prompt(root_error, errors, blast_radius)

            resp = client.messages.create(
                model=config.MODEL_NAME,
                max_tokens=512,
                temperature=config.ANALYST_TEMPERATURE,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.content[0].text

        elif config.LLM_PROVIDER == "openai":
            from openai import OpenAI

            client = OpenAI(api_key=config.OPENAI_API_KEY)
            prompt = _build_analyst_prompt(root_error, errors, blast_radius)

            resp = client.chat.completions.create(
                model=config.MODEL_NAME,
                temperature=config.ANALYST_TEMPERATURE,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.choices[0].message.content
        else:
            return _generate_summary_mock(root_error, blast_radius)

        # parse structured response
        parsed = _parse_llm_response(text)
        return parsed.get("root_cause", ""), parsed.get("recommended_action", "")

    except Exception as exc:
        log.warning(
            f"LLM call failed, falling back to template: {exc}",
            extra={"trace_id": trace_id, "node": "analyst"},
        )
        return _generate_summary_mock(root_error, blast_radius)


def _build_analyst_prompt(
    root_error: NetworkError,
    errors: list[NetworkError],
    blast_radius: list[str],
) -> str:
    errors_json = json.dumps(
        [e.model_dump(mode="json") for e in errors], indent=2, default=str
    )
    return f"""You are a senior network engineer performing root cause analysis.

Given the following network errors, provide a concise root cause analysis.

ERRORS:
{errors_json}

PRIMARY SUSPECT DEVICE: {root_error.device_id} ({root_error.device_type})
BLAST RADIUS: {', '.join(blast_radius) if blast_radius else 'None identified'}

Respond in JSON with exactly these keys:
- "root_cause": A 2-3 sentence technical explanation of the root cause. MUST include the device ID "{root_error.device_id}".
- "recommended_action": A specific remediation step.

JSON response:"""


def _parse_llm_response(text: str) -> dict:
    """Best-effort JSON extraction from LLM output."""
    text = text.strip()
    # handle markdown code fences
    if "```" in text:
        start = text.find("{")
        end = text.rfind("}") + 1
        text = text[start:end]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"root_cause": text, "recommended_action": "Review logs manually."}


# -- Public entry point (called by the graph) --


def run_analyst(state: dict) -> dict:
    """
    LangGraph node function.

    Takes the graph state dict, runs analysis, returns updated state.
    LangGraph merges the returned dict into the existing state.
    """
    trace_id = state.get("trace_id", "no-trace")

    with trace_span("analyst.run", trace_id=trace_id, logger=log):
        # Step 1: fetch data via tool
        with trace_span("analyst.fetch_data", trace_id=trace_id, logger=log):
            tool_response = fetch_network_errors(
                scenario_index=state.get("scenario_index")
            )

        if not tool_response.errors:
            log.info("No errors found — nothing to analyze", extra={"trace_id": trace_id})
            return {
                "tool_response": tool_response.model_dump(mode="json"),
                "error": "NO_ERRORS_FOUND",
            }

        # Step 2: identify root cause device
        with trace_span("analyst.correlate", trace_id=trace_id, logger=log):
            root_error = _find_root_device(tool_response.errors)
            blast_radius = _compute_blast_radius(root_error.device_id)
            evidence = _build_evidence(tool_response.errors)
            severity = _SEVERITY_MAP.get(root_error.error_type, Severity.MEDIUM)

        # Step 3: generate human-readable summary
        with trace_span("analyst.summarize", trace_id=trace_id, logger=log):
            if config.LLM_PROVIDER == "mock":
                root_cause_text, action = _generate_summary_mock(root_error, blast_radius)
                confidence = 0.85  # deterministic path = high confidence
            else:
                root_cause_text, action = _generate_summary_llm(
                    root_error, tool_response.errors, blast_radius, trace_id
                )
                confidence = 0.72  # LLM path = slightly lower (hallucination risk)

        analysis = RootCauseAnalysis(
            root_cause=root_cause_text,
            affected_device_id=root_error.device_id,
            affected_device_type=root_error.device_type,
            error_type=root_error.error_type,
            severity=severity,
            blast_radius=blast_radius,
            evidence=evidence,
            recommended_action=action,
            confidence=confidence,
            raw_error_count=len(tool_response.errors),
        )

        log.info(
            f"Analysis complete: root_cause_device={analysis.affected_device_id}, "
            f"severity={analysis.severity.value}",
            extra={"trace_id": trace_id, "node": "analyst"},
        )

        return {
            "tool_response": tool_response.model_dump(mode="json"),
            "analysis": analysis.model_dump(mode="json"),
        }
