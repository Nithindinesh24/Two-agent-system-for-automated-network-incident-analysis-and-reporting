"""
LangGraph orchestration — the control plane for the triage pipeline.

Graph topology:

    [fetch_and_analyze] ──→ (should_retry?) ──→ [format_report] ──→ END
                              │
                              └── yes ──→ [fetch_and_analyze] (loop back)
                              └── error ──→ END (fail-fast)

Why LangGraph over AutoGen:
  - Explicit state machine — you can SEE the control flow in code
  - No implicit message-passing magic that hides failure modes
  - Conditional edges give us retry/fail-fast without callback hell
  - State is a typed dict with explicit reducers — no "where did my
    data go?" debugging sessions

Trade-off: less "autonomous" than AutoGen's conversational agents.
That's a feature, not a bug, for NOC triage where you want determinism.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Optional, TypedDict

from langgraph.graph import END, StateGraph

from agents.analyst import run_analyst
from agents.reporter import run_reporter
from observability import get_logger, trace_span

log = get_logger("graph")


# -- Typed state schema --
# Using Annotated with a reducer so LangGraph merges state correctly
# across nodes. Without this, only the last node's return dict survives.

def _keep_latest(existing: Any, new: Any) -> Any:
    """Reducer: new value wins if not None, otherwise keep existing."""
    return new if new is not None else existing


class TriageState(TypedDict, total=False):
    # inputs
    trace_id: Annotated[str, _keep_latest]
    scenario_index: Annotated[Optional[int], _keep_latest]
    max_retries: Annotated[int, _keep_latest]
    retry_count: Annotated[int, _keep_latest]

    # intermediate
    tool_response: Annotated[Optional[dict], _keep_latest]
    analysis: Annotated[Optional[dict], _keep_latest]

    # output
    report: Annotated[Optional[dict], _keep_latest]

    # control
    error: Annotated[Optional[str], _keep_latest]


def _should_continue(state: TriageState) -> str:
    """
    Conditional edge: decide what happens after the analyst runs.

    Three outcomes:
      - "format_report": analysis succeeded, hand off to reporter
      - "retry_analyst": analysis failed but we haven't exhausted retries
      - "abort": unrecoverable error or retry budget blown
    """
    error = state.get("error")
    analysis = state.get("analysis")

    if analysis is not None and error is None:
        return "format_report"

    retry_count = state.get("retry_count", 0)
    max_retries = state.get("max_retries", 2)

    if error == "NO_ERRORS_FOUND":
        # Not a failure — just nothing to report. Don't retry.
        log.info("No errors in monitoring data — pipeline complete (no incident)")
        return "abort"

    if retry_count < max_retries:
        log.warning(
            f"Analyst failed (attempt {retry_count + 1}/{max_retries}), retrying...",
            extra={"trace_id": state.get("trace_id", "")},
        )
        return "retry_analyst"

    log.error(
        f"Analyst failed after {max_retries} retries — aborting",
        extra={"trace_id": state.get("trace_id", "")},
    )
    return "abort"


def _increment_retry(state: TriageState) -> dict:
    """Bump the retry counter before looping back to the analyst."""
    return {
        "retry_count": state.get("retry_count", 0) + 1,
        "error": None,
        "analysis": None,
    }


def build_graph() -> StateGraph:
    """
    Construct and compile the triage pipeline graph.

    Returns a compiled graph that can be invoked with .invoke(state_dict).
    """
    workflow = StateGraph(TriageState)

    # -- nodes --
    workflow.add_node("fetch_and_analyze", run_analyst)
    workflow.add_node("format_report", run_reporter)
    workflow.add_node("retry_gate", _increment_retry)

    # -- edges --
    workflow.set_entry_point("fetch_and_analyze")

    workflow.add_conditional_edges(
        "fetch_and_analyze",
        _should_continue,
        {
            "format_report": "format_report",
            "retry_analyst": "retry_gate",
            "abort": END,
        },
    )

    workflow.add_edge("retry_gate", "fetch_and_analyze")
    workflow.add_edge("format_report", END)

    return workflow.compile()


def run_pipeline(
    scenario_index: int | None = None,
    trace_id: str | None = None,
    max_retries: int = 2,
) -> dict[str, Any]:
    """
    High-level entry point. Builds the graph and runs it once.

    Args:
        scenario_index: Which failure scenario to simulate (0-2). None = random.
        trace_id: Trace ID for observability. Auto-generated if None.
        max_retries: How many times to retry the analyst before failing.

    Returns:
        Final state dict with tool_response, analysis, and report.
    """
    import uuid

    tid = trace_id or uuid.uuid4().hex[:12]
    graph = build_graph()

    initial_state: TriageState = {
        "trace_id": tid,
        "scenario_index": scenario_index,
        "max_retries": max_retries,
        "retry_count": 0,
    }

    with trace_span("pipeline.run", trace_id=tid, logger=log, scenario=scenario_index):
        result = graph.invoke(initial_state)

    return result
