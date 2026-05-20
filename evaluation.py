"""
Evaluation harness for the triage pipeline.

Three metrics:
  1. Task Success  — did the reporter faithfully propagate the router ID?
  2. Groundedness  — is the report grounded in the actual error data?
  3. Relevance     — does the report address the right error type?

These are intentionally simple, rule-based checks. In a real eval suite
you'd run these on a larger dataset and track pass rates over time.
LLM-as-judge is overkill here since the contract is well-defined.

Usage:
    result = run_pipeline(scenario_index=0)
    report = evaluate_pipeline_run(result)
    print(report)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import config
from observability import get_logger, get_span_log

log = get_logger("evaluation")


@dataclass
class EvalResult:
    metric: str
    passed: bool
    score: float  # 0.0 - 1.0
    detail: str
    evidence: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        return f"[{status}] {self.metric}: {self.score:.2f} — {self.detail}"


@dataclass
class EvalReport:
    results: list[EvalResult] = field(default_factory=list)
    all_passed: bool = False
    summary: str = ""

    def __str__(self) -> str:
        lines = [
            "=" * 60,
            "EVALUATION REPORT",
            "=" * 60,
        ]
        for r in self.results:
            lines.append(str(r))
            if r.evidence:
                for e in r.evidence:
                    lines.append(f"    ↳ {e}")
        lines.append("-" * 60)
        lines.append(f"Overall: {'ALL PASSED' if self.all_passed else 'FAILURES DETECTED'}")
        lines.append(self.summary)
        lines.append("=" * 60)
        return "\n".join(lines)


def _eval_task_success(state: dict) -> EvalResult:
    """
    Core metric: does the final report contain the device ID
    that the analyst identified as the root cause?

    This is THE eval that matters — if the reporter loses the device ID,
    the report is useless to the on-call engineer.
    """
    analysis = state.get("analysis", {})
    report = state.get("report", {})

    if not analysis or not report:
        return EvalResult(
            metric="task_success",
            passed=False,
            score=0.0,
            detail="Missing analysis or report in pipeline output",
        )

    device_id = analysis.get("affected_device_id", "")
    if not device_id:
        return EvalResult(
            metric="task_success",
            passed=False,
            score=0.0,
            detail="Analyst did not identify a device ID",
        )

    # Check every text field in the report for the device ID
    text_fields = [
        ("title", report.get("title", "")),
        ("executive_summary", report.get("executive_summary", "")),
        ("root_cause_detail", report.get("root_cause_detail", "")),
        ("affected_device_id", report.get("affected_device_id", "")),
    ]

    found_in = [name for name, text in text_fields if device_id in text]
    missing_from = [name for name, text in text_fields if device_id not in text]

    passed = len(found_in) >= 2  # must appear in at least 2 fields
    score = len(found_in) / len(text_fields)

    evidence = [f"Device ID '{device_id}' found in: {', '.join(found_in)}"]
    if missing_from:
        evidence.append(f"Missing from: {', '.join(missing_from)}")

    return EvalResult(
        metric="task_success",
        passed=passed,
        score=score,
        detail=f"Device ID propagation: {len(found_in)}/{len(text_fields)} fields",
        evidence=evidence,
    )


def _eval_groundedness(state: dict) -> EvalResult:
    """
    Is the report grounded in actual error data?

    Checks:
    - Severity in report matches analyst's severity
    - Timeline entries in report are traceable to tool response errors
    - No hallucinated device IDs in the report
    """
    analysis = state.get("analysis", {})
    report = state.get("report", {})
    tool_resp = state.get("tool_response", {})

    if not all([analysis, report, tool_resp]):
        return EvalResult(
            metric="groundedness",
            passed=False,
            score=0.0,
            detail="Incomplete pipeline output",
        )

    checks_passed = 0
    total_checks = 3
    evidence = []

    # Check 1: severity consistency
    if report.get("severity") == analysis.get("severity"):
        checks_passed += 1
        evidence.append("Severity matches between analysis and report")
    else:
        evidence.append(
            f"Severity mismatch: analysis={analysis.get('severity')}, "
            f"report={report.get('severity')}"
        )

    # Check 2: timeline is traceable
    report_timeline = report.get("timeline", [])
    known_devices = {e.get("device_id") for e in tool_resp.get("errors", [])}
    timeline_devices_valid = all(
        any(dev in line for dev in known_devices)
        for line in report_timeline
        if line.strip()
    )
    if timeline_devices_valid and report_timeline:
        checks_passed += 1
        evidence.append("All timeline entries reference known devices")
    elif not report_timeline:
        evidence.append("No timeline entries in report")
    else:
        evidence.append("Timeline contains references to unknown devices")

    # Check 3: no hallucinated device IDs in executive summary
    all_known_ids = known_devices | {analysis.get("affected_device_id", "")}
    # crude check: any string that looks like a device ID but isn't known
    import re
    mentioned_ids = set(re.findall(r"[A-Z]{2,3}-[A-Z]+-[A-Z0-9]+", report.get("executive_summary", "")))
    hallucinated = mentioned_ids - all_known_ids
    if not hallucinated:
        checks_passed += 1
        evidence.append("No hallucinated device IDs detected")
    else:
        evidence.append(f"Hallucinated device IDs: {hallucinated}")

    score = checks_passed / total_checks
    passed = score >= config.GROUNDEDNESS_THRESHOLD

    return EvalResult(
        metric="groundedness",
        passed=passed,
        score=score,
        detail=f"{checks_passed}/{total_checks} groundedness checks passed",
        evidence=evidence,
    )


def _eval_relevance(state: dict) -> EvalResult:
    """
    Does the report address the correct error type?

    A report about latency when the actual issue is a BGP flap
    would be dangerously misleading.
    """
    analysis = state.get("analysis", {})
    report = state.get("report", {})

    if not analysis or not report:
        return EvalResult(
            metric="relevance",
            passed=False,
            score=0.0,
            detail="Incomplete pipeline output",
        )

    error_type = analysis.get("error_type", "")
    # normalize for text matching
    error_keywords = error_type.replace("_", " ").lower().split()

    text_to_check = " ".join([
        report.get("title", ""),
        report.get("executive_summary", ""),
        report.get("root_cause_detail", ""),
    ]).lower()

    matched_keywords = [kw for kw in error_keywords if kw in text_to_check]
    score = len(matched_keywords) / max(len(error_keywords), 1)
    passed = score >= config.RELEVANCE_THRESHOLD

    evidence = [f"Error type: {error_type}"]
    evidence.append(f"Keywords matched in report: {matched_keywords}")

    return EvalResult(
        metric="relevance",
        passed=passed,
        score=score,
        detail=f"Error type coverage: {len(matched_keywords)}/{len(error_keywords)} keywords",
        evidence=evidence,
    )


def _eval_latency(state: dict) -> EvalResult:
    """
    Operational metric: was the pipeline fast enough?
    NOC triage should complete in seconds, not minutes.
    """
    spans = get_span_log()
    pipeline_spans = [s for s in spans if s.name == "pipeline.run"]

    if not pipeline_spans:
        return EvalResult(
            metric="latency",
            passed=True,  # can't fail what we can't measure
            score=1.0,
            detail="No pipeline spans found (may be running outside traced context)",
        )

    latest = pipeline_spans[-1]
    latency_ms = latest.duration_ms
    threshold_ms = 30_000  # 30 seconds — generous for LLM calls

    passed = latency_ms < threshold_ms
    score = min(1.0, threshold_ms / max(latency_ms, 1))

    return EvalResult(
        metric="latency",
        passed=passed,
        score=round(score, 3),
        detail=f"Pipeline completed in {latency_ms:.0f}ms (threshold: {threshold_ms}ms)",
        evidence=[f"Span breakdown: {len(spans)} spans recorded"],
    )


def evaluate_pipeline_run(state: dict) -> EvalReport:
    """
    Run all evals against a completed pipeline state.

    Returns an EvalReport with pass/fail for each metric.
    """
    results = [
        _eval_task_success(state),
        _eval_groundedness(state),
        _eval_relevance(state),
        _eval_latency(state),
    ]

    all_passed = all(r.passed for r in results)
    pass_count = sum(1 for r in results if r.passed)

    summary = (
        f"{pass_count}/{len(results)} metrics passed. "
        f"Avg score: {sum(r.score for r in results) / len(results):.2f}"
    )

    return EvalReport(results=results, all_passed=all_passed, summary=summary)
