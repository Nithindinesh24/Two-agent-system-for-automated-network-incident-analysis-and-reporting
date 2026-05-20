"""
Streamlit UI for the NOC Incident Triage pipeline.

Run:
    LLM_PROVIDER=mock streamlit run app.py

With a real LLM:
    ANTHROPIC_API_KEY=sk-... LLM_PROVIDER=anthropic streamlit run app.py
"""

import os
import sys
import json
import time

import streamlit as st

# -- page config (must be first st call) --
st.set_page_config(
    page_title="NOC Incident Triage",
    page_icon="🔧",
    layout="wide",
    initial_sidebar_state="expanded",
)

from graph import run_pipeline
from evaluation import evaluate_pipeline_run
from observability import clear_span_log, get_span_log
from tools import TOPOLOGY
import config


# ────────────────────────────────────────────────────────────
# Sidebar — controls
# ────────────────────────────────────────────────────────────

with st.sidebar:
    st.markdown("## Pipeline Controls")

    scenario_options = {
        "Random": None,
        "0 — Core Router Latency (RTR-CORE-A1)": 0,
        "1 — BGP Flap (RTR-CORE-B1)": 1,
        "2 — Firewall OOM (FW-EDGE-A1)": 2,
    }
    selected_scenario = st.selectbox(
        "Failure Scenario",
        options=list(scenario_options.keys()),
        index=0,
    )
    scenario_index = scenario_options[selected_scenario]

    max_retries = st.slider("Max Retries", min_value=0, max_value=5, value=2)

    st.divider()

    st.markdown("## Configuration")
    provider = os.getenv("LLM_PROVIDER", "mock")
    st.markdown(f"**LLM Provider:** `{provider}`")
    if provider != "mock":
        st.markdown(f"**Model:** `{config.MODEL_NAME}`")
    else:
        st.caption("Running in mock mode — no API key needed.")

    st.divider()

    # topology viewer
    with st.expander("Network Topology", expanded=False):
        for device_id, info in TOPOLOGY.items():
            downstream = ", ".join(info["downstream"]) if info["downstream"] else "—"
            st.markdown(
                f"**{device_id}** ({info['type']})\n"
                f"<small>{info['region']} → {downstream}</small>",
                unsafe_allow_html=True,
            )


# ────────────────────────────────────────────────────────────
# Main content
# ────────────────────────────────────────────────────────────

st.markdown("# NOC Incident Triage")
st.caption("Two-agent pipeline: Analyst → Reporter | LangGraph orchestration")

run_col, status_col = st.columns([1, 3])

with run_col:
    run_clicked = st.button("Run Pipeline", type="primary", use_container_width=True)

# -- Session state for persisting results --
if "pipeline_result" not in st.session_state:
    st.session_state.pipeline_result = None
    st.session_state.eval_report = None
    st.session_state.spans = []
    st.session_state.run_time = 0

if run_clicked:
    clear_span_log()

    with st.spinner("Running triage pipeline..."):
        t0 = time.time()
        result = run_pipeline(
            scenario_index=scenario_index,
            max_retries=max_retries,
        )
        elapsed = time.time() - t0

    st.session_state.pipeline_result = result
    st.session_state.eval_report = evaluate_pipeline_run(result)
    st.session_state.spans = get_span_log()
    st.session_state.run_time = elapsed

    with status_col:
        if result.get("report"):
            st.success(f"Pipeline completed in {elapsed:.2f}s")
        elif result.get("error") == "NO_ERRORS_FOUND":
            st.info("No incidents detected — all clear.")
        else:
            st.error(f"Pipeline failed: {result.get('error', 'unknown')}")


# ────────────────────────────────────────────────────────────
# Results display
# ────────────────────────────────────────────────────────────

result = st.session_state.pipeline_result

if result and result.get("report"):
    report = result["report"]
    analysis = result.get("analysis", {})

    # -- Severity banner --
    severity = report.get("severity", "unknown")
    severity_colors = {
        "critical": ("🔴", "#dc2626"),
        "high": ("🟠", "#ea580c"),
        "medium": ("🟡", "#ca8a04"),
        "low": ("🟢", "#16a34a"),
        "info": ("🔵", "#2563eb"),
    }
    icon, color = severity_colors.get(severity, ("⚪", "#6b7280"))

    st.markdown(
        f"""<div style="
            padding: 12px 16px;
            border-left: 4px solid {color};
            background: {color}11;
            border-radius: 4px;
            margin: 16px 0;
        ">
            <span style="font-size: 1.1em; font-weight: 600;">{icon} {report['title']}</span>
            <br/>
            <small style="color: #6b7280;">Incident ID: {report['incident_id']} |
            Confidence: {report.get('analyst_confidence', 0):.0%}</small>
        </div>""",
        unsafe_allow_html=True,
    )

    # -- Report tabs --
    tab_report, tab_eval, tab_trace, tab_raw = st.tabs([
        "📋 Incident Report",
        "✅ Evaluation",
        "🔍 Trace Spans",
        "{ } Raw Data",
    ])

    with tab_report:
        st.markdown("### Executive Summary")
        st.markdown(report["executive_summary"])

        st.markdown("### Root Cause")
        st.markdown(report["root_cause_detail"])

        col1, col2 = st.columns(2)
        with col1:
            st.markdown("### Affected Device")
            device_id = report["affected_device_id"]
            device_info = TOPOLOGY.get(device_id, {})
            st.markdown(
                f"**{device_id}** ({device_info.get('type', '?')})\n\n"
                f"Region: `{device_info.get('region', '?')}`"
            )

            if analysis.get("blast_radius"):
                st.markdown("**Blast Radius:**")
                for d in analysis["blast_radius"]:
                    st.markdown(f"- `{d}`")

        with col2:
            st.markdown("### Mitigation Steps")
            for i, step in enumerate(report.get("mitigation_steps", []), 1):
                st.markdown(f"{i}. {step}")

        if report.get("timeline"):
            st.markdown("### Timeline")
            for entry in report["timeline"]:
                st.code(entry, language=None)

        if report.get("stakeholder_notes"):
            st.markdown("### Notes")
            st.info(report["stakeholder_notes"])

    with tab_eval:
        eval_report = st.session_state.eval_report
        if eval_report:
            # summary metrics
            cols = st.columns(4)
            for i, r in enumerate(eval_report.results):
                with cols[i]:
                    delta_color = "normal" if r.passed else "inverse"
                    st.metric(
                        label=r.metric.replace("_", " ").title(),
                        value=f"{r.score:.0%}",
                        delta="PASS" if r.passed else "FAIL",
                        delta_color=delta_color,
                    )

            st.divider()

            # detail per metric
            for r in eval_report.results:
                status = "✅" if r.passed else "❌"
                with st.expander(f"{status} {r.metric} — {r.detail}"):
                    for e in r.evidence:
                        st.markdown(f"- {e}")

            st.divider()
            overall = "ALL PASSED" if eval_report.all_passed else "FAILURES DETECTED"
            overall_color = "green" if eval_report.all_passed else "red"
            st.markdown(
                f"**Overall:** :{overall_color}[{overall}] — {eval_report.summary}"
            )

    with tab_trace:
        spans = st.session_state.spans
        if spans:
            # span timeline table
            span_data = []
            for s in spans:
                span_data.append({
                    "Span": s.name,
                    "Duration (ms)": round(s.duration_ms, 2),
                    "Trace ID": s.trace_id[:8],
                    "Span ID": s.span_id,
                    "Error": s.error or "",
                })
            st.dataframe(span_data, use_container_width=True, hide_index=True)

            # simple waterfall
            st.markdown("### Waterfall")
            if spans:
                min_start = min(s.start for s in spans)
                max_end = max(s.end for s in spans)
                total_range = max_end - min_start or 1

                for s in spans:
                    offset_pct = ((s.start - min_start) / total_range) * 100
                    width_pct = max((s.duration_ms / (total_range * 1000)) * 100, 1)
                    bar_color = "#dc2626" if s.error else "#2563eb"
                    st.markdown(
                        f"""<div style="display:flex; align-items:center; margin:2px 0; font-size:12px;">
                            <span style="width:160px; text-align:right; padding-right:8px;
                                         color:#6b7280; flex-shrink:0;">{s.name}</span>
                            <div style="flex:1; position:relative; height:18px; background:#f3f4f6;
                                        border-radius:3px;">
                                <div style="position:absolute; left:{offset_pct}%; width:{width_pct}%;
                                            height:100%; background:{bar_color}; border-radius:3px;
                                            min-width:2px;"></div>
                            </div>
                            <span style="width:70px; text-align:right; padding-left:6px;
                                         color:#6b7280; flex-shrink:0;">{s.duration_ms:.1f}ms</span>
                        </div>""",
                        unsafe_allow_html=True,
                    )
        else:
            st.info("Run the pipeline to see trace data.")

    with tab_raw:
        raw_tabs = st.tabs(["Report JSON", "Analysis JSON", "Tool Response"])
        with raw_tabs[0]:
            st.json(report)
        with raw_tabs[1]:
            st.json(analysis)
        with raw_tabs[2]:
            st.json(result.get("tool_response", {}))

elif result and result.get("error") == "NO_ERRORS_FOUND":
    st.info("Monitoring returned zero errors — no incident to triage. Try a different scenario.")

elif result is None:
    # first load — show instructions
    st.markdown("---")
    st.markdown(
        "Select a failure scenario from the sidebar and click **Run Pipeline** "
        "to trigger the triage workflow."
    )

    col1, col2, col3 = st.columns(3)
    with col1:
        st.markdown("#### Scenario 0")
        st.markdown("Core router latency spike on **RTR-CORE-A1** due to a bad line card. "
                     "Cascades to 4 downstream devices.")
    with col2:
        st.markdown("#### Scenario 1")
        st.markdown("BGP session flapping on **RTR-CORE-B1** — peer instability "
                     "causing CPU spike from bgpd process.")
    with col3:
        st.markdown("#### Scenario 2")
        st.markdown("Memory exhaustion on **FW-EDGE-A1** — connection table full, "
                     "causing packet drops.")
