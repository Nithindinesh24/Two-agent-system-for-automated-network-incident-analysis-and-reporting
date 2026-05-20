"""
Integration tests for the triage pipeline.

Run: LLM_PROVIDER=mock pytest tests/ -v
"""

from __future__ import annotations

import os
import sys

# ensure project root is on the path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["LLM_PROVIDER"] = "mock"  # tests should never hit a real API

import pytest
from graph import run_pipeline
from evaluation import evaluate_pipeline_run, _eval_task_success
from observability import clear_span_log, get_span_log
from tools import fetch_network_errors


class TestTools:
    def test_fetch_returns_errors(self):
        resp = fetch_network_errors(scenario_index=0)
        assert len(resp.errors) > 0
        assert resp.total_devices > 0

    def test_all_scenarios_produce_errors(self):
        for i in range(3):
            resp = fetch_network_errors(scenario_index=i)
            assert len(resp.errors) >= 2, f"Scenario {i} produced fewer than 2 errors"

    def test_scenario_wraps_around(self):
        """scenario_index=3 should wrap to scenario 0"""
        r0 = fetch_network_errors(scenario_index=0)
        r3 = fetch_network_errors(scenario_index=3)
        assert r0.errors[0].device_id == r3.errors[0].device_id


class TestPipeline:
    @pytest.fixture(autouse=True)
    def _clear_spans(self):
        clear_span_log()
        yield

    @pytest.mark.parametrize("scenario", [0, 1, 2])
    def test_pipeline_produces_report(self, scenario):
        state = run_pipeline(scenario_index=scenario)
        assert state.get("report") is not None, f"Scenario {scenario}: no report"
        assert state["report"]["affected_device_id"] != ""

    @pytest.mark.parametrize("scenario", [0, 1, 2])
    def test_device_id_propagation(self, scenario):
        """THE critical test: analyst's device ID must reach the report."""
        state = run_pipeline(scenario_index=scenario)
        analyst_device = state["analysis"]["affected_device_id"]
        report_device = state["report"]["affected_device_id"]
        assert analyst_device == report_device

        # also check it's in the text
        assert analyst_device in state["report"]["executive_summary"]

    def test_eval_harness_passes_for_good_run(self):
        state = run_pipeline(scenario_index=0)
        eval_report = evaluate_pipeline_run(state)
        assert eval_report.all_passed, f"Eval failures: {eval_report}"

    def test_eval_catches_missing_device_id(self):
        """Simulate a buggy reporter that drops the device ID."""
        state = run_pipeline(scenario_index=0)
        # tamper with the report
        state["report"]["executive_summary"] = "Something went wrong somewhere."
        state["report"]["title"] = "Incident"
        state["report"]["affected_device_id"] = ""
        state["report"]["root_cause_detail"] = "Unknown issue."

        result = _eval_task_success(state)
        assert not result.passed

    def test_spans_are_recorded(self):
        run_pipeline(scenario_index=0)
        spans = get_span_log()
        span_names = [s.name for s in spans]
        assert "pipeline.run" in span_names
        assert "analyst.run" in span_names
        assert "reporter.run" in span_names


class TestEdgeCases:
    def test_pipeline_with_trace_id(self):
        state = run_pipeline(scenario_index=0, trace_id="test-trace-123")
        assert state.get("report") is not None

    def test_retry_count_stays_bounded(self):
        """Even if something fails, we shouldn't loop forever."""
        state = run_pipeline(scenario_index=0, max_retries=0)
        # with 0 retries and a valid scenario, it should still work
        assert state.get("report") is not None
