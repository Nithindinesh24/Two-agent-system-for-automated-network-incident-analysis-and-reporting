#!/usr/bin/env python3
"""
NOC Incident Triage Pipeline — main entry point.

Usage:
    # Run with mock LLM (no API key needed):
    LLM_PROVIDER=mock python main.py

    # Run with Anthropic:
    ANTHROPIC_API_KEY=sk-... python main.py

    # Run a specific scenario:
    LLM_PROVIDER=mock python main.py --scenario 0

    # Run all scenarios + eval:
    LLM_PROVIDER=mock python main.py --all
"""

from __future__ import annotations

import argparse
import json
import sys

from graph import run_pipeline
from evaluation import evaluate_pipeline_run
from observability import clear_span_log, get_logger, get_span_log

log = get_logger("main")


def _print_report(state: dict) -> None:
    """Pretty-print the incident report from pipeline output."""
    report = state.get("report")
    if not report:
        print("\n⚠  No report generated.\n")
        if state.get("error"):
            print(f"   Error: {state['error']}")
        return

    print(f"\n{'─' * 60}")
    print(f"INCIDENT REPORT: {report['incident_id']}")
    print(f"{'─' * 60}")
    print(f"Title:    {report['title']}")
    print(f"Severity: {report['severity']}")
    print(f"Device:   {report['affected_device_id']}")
    print(f"\n--- Executive Summary ---")
    print(report['executive_summary'])
    print(f"\n--- Root Cause ---")
    print(report['root_cause_detail'])
    print(f"\n--- Timeline ---")
    for line in report.get('timeline', []):
        print(f"  {line}")
    print(f"\n--- Mitigation ---")
    for step in report.get('mitigation_steps', []):
        print(f"  • {step}")
    if report.get('stakeholder_notes'):
        print(f"\n--- Notes ---")
        print(f"  {report['stakeholder_notes']}")
    print(f"{'─' * 60}\n")


def run_single(scenario_index: int | None = None, verbose: bool = False) -> bool:
    """Run a single pipeline execution. Returns True if all evals pass."""
    clear_span_log()

    label = f"scenario {scenario_index}" if scenario_index is not None else "random scenario"
    print(f"\n▶ Running pipeline ({label})...")

    state = run_pipeline(scenario_index=scenario_index)
    _print_report(state)

    eval_report = evaluate_pipeline_run(state)
    print(eval_report)

    if verbose:
        spans = get_span_log()
        print(f"\n--- Trace spans ({len(spans)}) ---")
        for s in spans:
            err = f" [ERROR: {s.error}]" if s.error else ""
            print(f"  {s.name}: {s.duration_ms:.1f}ms{err}")

    return eval_report.all_passed


def run_all(verbose: bool = False) -> None:
    """Run all 3 scenarios and aggregate eval results."""
    results = []
    for i in range(3):
        passed = run_single(scenario_index=i, verbose=verbose)
        results.append((i, passed))

    print(f"\n{'=' * 60}")
    print("AGGREGATE RESULTS")
    print(f"{'=' * 60}")
    for idx, passed in results:
        status = "PASS" if passed else "FAIL"
        print(f"  Scenario {idx}: {status}")
    total_passed = sum(1 for _, p in results if p)
    print(f"\n  {total_passed}/{len(results)} scenarios passed all evals")
    print(f"{'=' * 60}")

    if total_passed < len(results):
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="NOC Incident Triage Pipeline")
    parser.add_argument(
        "--scenario", type=int, default=None,
        help="Scenario index (0=latency, 1=bgp_flap, 2=firewall_oom). Default: random"
    )
    parser.add_argument(
        "--all", action="store_true",
        help="Run all scenarios with evaluation"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show trace spans"
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Output raw pipeline state as JSON (for programmatic use)"
    )
    args = parser.parse_args()

    if args.all:
        run_all(verbose=args.verbose)
    elif args.json:
        state = run_pipeline(scenario_index=args.scenario)
        print(json.dumps(state, indent=2, default=str))
    else:
        passed = run_single(scenario_index=args.scenario, verbose=args.verbose)
        sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
