"""
Reporter Agent — the "compliance writer" in the pipeline.

Responsibilities:
  1. Receive the structured RootCauseAnalysis from the Analyst
  2. Format it into a professional, stakeholder-ready IncidentReport
  3. Ensure all critical fields (device IDs, severity, timestamps) are
     faithfully propagated — this is what the eval harness checks.

Design note:
  The Reporter deliberately does NOT re-analyze the data. Its job is
  formatting and narrative, not investigation. This separation matters:
  if the report is wrong, you know the bug is in the Analyst, not here.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import config
from models import IncidentReport, RootCauseAnalysis, Severity
from observability import get_logger, trace_span

log = get_logger("agent.reporter")


_SEVERITY_LABELS = {
    Severity.CRITICAL: "P1 — CRITICAL",
    Severity.HIGH: "P2 — HIGH",
    Severity.MEDIUM: "P3 — MEDIUM",
    Severity.LOW: "P4 — LOW",
    Severity.INFO: "P5 — INFO",
}


def _format_report_mock(analysis: RootCauseAnalysis) -> IncidentReport:
    """
    Template-based report generation.
    Deterministic, always includes the device ID (by construction).
    """
    sev_label = _SEVERITY_LABELS.get(analysis.severity, "UNKNOWN")

    title = (
        f"[{sev_label}] {analysis.error_type.value.replace('_', ' ').title()} — "
        f"{analysis.affected_device_id}"
    )

    exec_summary = (
        f"At {analysis.analysis_timestamp.strftime('%Y-%m-%d %H:%M UTC')}, "
        f"monitoring detected {analysis.error_type.value.replace('_', ' ')} on "
        f"{analysis.affected_device_id} ({analysis.affected_device_type}) "
        f"with severity {analysis.severity.value.upper()}. "
        f"{len(analysis.blast_radius)} downstream device(s) affected."
    )

    timeline = list(analysis.evidence)

    mitigation = [
        analysis.recommended_action,
        f"Monitor {analysis.affected_device_id} for recurrence over next 4 hours.",
    ]
    if analysis.blast_radius:
        mitigation.append(
            f"Verify connectivity on downstream devices: {', '.join(analysis.blast_radius)}."
        )

    stakeholder_note = (
        f"Analyst confidence: {analysis.confidence:.0%}. "
        f"Total errors correlated: {analysis.raw_error_count}."
    )
    if analysis.confidence < 0.6:
        stakeholder_note += " NOTE: Low confidence — manual review recommended."

    return IncidentReport(
        incident_id=analysis.incident_id,
        title=title,
        executive_summary=exec_summary,
        root_cause_detail=analysis.root_cause,
        affected_device_id=analysis.affected_device_id,
        severity=analysis.severity,
        timeline=timeline,
        mitigation_steps=mitigation,
        stakeholder_notes=stakeholder_note,
        analyst_confidence=analysis.confidence,
    )


def _format_report_llm(analysis: RootCauseAnalysis, trace_id: str) -> IncidentReport:
    """
    Use an LLM to write a polished narrative report.
    Falls back to template if the call fails.
    """
    try:
        analysis_json = json.dumps(analysis.model_dump(mode="json"), indent=2, default=str)
        prompt = f"""You are a senior NOC engineer writing an incident report for stakeholders.

Given this root cause analysis, produce a professional incident report.

ANALYSIS DATA:
{analysis_json}

CRITICAL REQUIREMENTS:
- The report MUST include the device ID "{analysis.affected_device_id}" in the executive summary and root cause detail.
- Use the exact incident ID "{analysis.incident_id}".
- Be specific and technical but accessible to non-engineers.

Respond in JSON with these keys:
- "title": Short incident title including severity and device ID
- "executive_summary": 2-3 sentence overview for leadership
- "root_cause_detail": Technical explanation (must mention {analysis.affected_device_id})
- "mitigation_steps": Array of specific remediation actions
- "stakeholder_notes": Any caveats or confidence notes

JSON response:"""

        if config.LLM_PROVIDER == "anthropic":
            import anthropic

            client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
            resp = client.messages.create(
                model=config.MODEL_NAME,
                max_tokens=768,
                temperature=config.REPORTER_TEMPERATURE,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.content[0].text

        elif config.LLM_PROVIDER == "openai":
            from openai import OpenAI

            client = OpenAI(api_key=config.OPENAI_API_KEY)
            resp = client.chat.completions.create(
                model=config.MODEL_NAME,
                temperature=config.REPORTER_TEMPERATURE,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.choices[0].message.content
        else:
            return _format_report_mock(analysis)

        parsed = _parse_reporter_response(text)
        return IncidentReport(
            incident_id=analysis.incident_id,
            title=parsed.get("title", f"Incident on {analysis.affected_device_id}"),
            executive_summary=parsed.get("executive_summary", ""),
            root_cause_detail=parsed.get("root_cause_detail", analysis.root_cause),
            affected_device_id=analysis.affected_device_id,
            severity=analysis.severity,
            timeline=list(analysis.evidence),
            mitigation_steps=parsed.get("mitigation_steps", [analysis.recommended_action]),
            stakeholder_notes=parsed.get("stakeholder_notes", ""),
            analyst_confidence=analysis.confidence,
        )

    except Exception as exc:
        log.warning(
            f"Reporter LLM call failed, falling back to template: {exc}",
            extra={"trace_id": trace_id, "node": "reporter"},
        )
        return _format_report_mock(analysis)


def _parse_reporter_response(text: str) -> dict:
    text = text.strip()
    if "```" in text:
        start = text.find("{")
        end = text.rfind("}") + 1
        text = text[start:end]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"executive_summary": text}


# -- Public entry point (called by the graph) --


def run_reporter(state: dict) -> dict:
    """
    LangGraph node function.

    Reads analysis from state, produces formatted report.
    """
    trace_id = state.get("trace_id", "no-trace")

    with trace_span("reporter.run", trace_id=trace_id, logger=log):
        raw_analysis = state.get("analysis")
        if raw_analysis is None:
            log.error("Reporter called with no analysis in state", extra={"trace_id": trace_id})
            return {"error": "MISSING_ANALYSIS"}

        # Rehydrate from dict → Pydantic model
        if isinstance(raw_analysis, dict):
            analysis = RootCauseAnalysis(**raw_analysis)
        else:
            analysis = raw_analysis

        with trace_span("reporter.format", trace_id=trace_id, logger=log):
            if config.LLM_PROVIDER == "mock":
                report = _format_report_mock(analysis)
            else:
                report = _format_report_llm(analysis, trace_id)

        # Sanity check: did we preserve the device ID?
        if analysis.affected_device_id not in report.executive_summary:
            log.warning(
                f"Device ID {analysis.affected_device_id} missing from executive summary — "
                f"falling back to template",
                extra={"trace_id": trace_id, "node": "reporter"},
            )
            report = _format_report_mock(analysis)

        log.info(
            f"Report generated: {report.incident_id} — {report.title}",
            extra={"trace_id": trace_id, "node": "reporter"},
        )

        return {"report": report.model_dump(mode="json")}
