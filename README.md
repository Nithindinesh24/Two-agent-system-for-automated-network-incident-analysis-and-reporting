# NOC Incident Triage — Multi-Agent Pipeline

Two-agent system for automated network incident analysis and reporting. Built on LangGraph with an explicit A2A handoff pattern.

## Architecture

```mermaid
flowchart TD
    subgraph DL["Data Layer"]
        MT["MT\nMock Telemetry"]
        TOPO["TOPO\nTopology"]
    end

    MT -->|JSON errors| AA
    TOPO -->|blast radius| AA

    subgraph AL["Agent Layer"]
        AA["AA\nAnalyst Agent"]
        RA["RA\nReporter Agent"]
    end

    AA -->|RootCauseAnalysis| CE

    subgraph ORCH["Orchestration"]
        CE["CE\nConditional Edge"]
        LG["LG\nLangGraph"]
        RG["RG\nRetry Guard"]

        CE -->|analysis OK| LG
        CE -->|retry| RG
        RG -->|abort| END_NODE
    end

    LG --> RA
    RG --> AA

    subgraph OBS["Observability"]
        ST["ST\nSpan Tracer"]
        SL["SL\nStructured Logger"]
        ST -->|log| SL
    end

    AA -.->|spans| ST
    RA -.->|spans| ST

    RA -->|IncidentReport| END_NODE["END"]

    END_NODE -->|final state| EVAL

    subgraph EVAL["Evaluation"]
        TS["TS\nTask Success"]
        GR["GR\nGroundedness"]
        RE["RE\nRelevance"]
        LA["LA\nLatency"]
    end

## Quick Start

```bash
pip install -r requirements.txt

# Run with mock LLM (no API key needed)
LLM_PROVIDER=mock python main.py --all -v

# Run with Anthropic
ANTHROPIC_API_KEY=sk-... python main.py --scenario 0

# Tests
LLM_PROVIDER=mock pytest tests/ -v
```

## Project Layout

```
├── main.py             # CLI entry point
├── config.py           # Env-based configuration
├── models.py           # Pydantic data contracts
├── tools.py            # Simulated monitoring tools + topology
├── graph.py            # LangGraph orchestration + conditional routing
├── evaluation.py       # Eval harness (4 metrics)
├── observability.py    # Structured logging + span tracking
├── agents/
│   ├── analyst.py      # Root cause analysis agent
│   └── reporter.py     # Incident report formatting agent
└── tests/
    └── test_pipeline.py
```

## Design Decisions

**LangGraph over AutoGen** — AutoGen's conversational agent pattern gives you "autonomy" at the cost of observability. In a NOC context, you want to see exactly which path the state machine took and why. LangGraph's explicit edges make the control flow auditable.

**Deterministic heuristics + optional LLM** — The analyst uses topology-aware heuristics for root cause identification, with an LLM layer on top for narrative generation. The heuristics are the source of truth; the LLM adds readability. This means the pipeline works without any API key (`LLM_PROVIDER=mock`) and the eval suite runs in CI.

**Fail-fast with bounded retries** — The conditional edge after the analyst has three outcomes: proceed, retry, or abort. Retries are capped (default: 2) and the counter is explicit in state. If monitoring returns zero errors, we don't retry — that's a valid "no incident" result, not a failure.

**Eval as code, not vibes** — Four metrics, all rule-based, all deterministic. The task success check (device ID propagation) is the one that matters most. If the reporter drops the device ID, the report is useless to the on-call engineer. The reporter has a built-in fallback: if the LLM-generated summary doesn't contain the device ID, it falls back to a template that does.

## Evaluation Log

### Why this design satisfies "Fail-Fast"

The pipeline has exactly three failure modes, each handled explicitly:

1. **No data from monitoring** — `_should_continue` returns `"abort"` immediately. No retries, no waiting. This is correct behavior, not an error.

2. **Analyst produces no analysis** — Conditional edge routes to retry with an incremented counter. After `max_retries` (default 2), we abort. The retry gate clears the error state so the analyst gets a clean slate.

3. **Reporter loses the device ID** — The reporter itself checks for this before returning. If the LLM output doesn't contain the device ID, it falls back to a deterministic template. This is a guardrail, not a retry — we don't re-invoke the LLM hoping for a better roll.

The eval harness validates all three paths. `test_eval_catches_missing_device_id` deliberately tampers with the report and confirms the eval flags it.

### Observability

Every node emits structured JSON logs with `trace_id` and `span_id`. Spans are recorded in-memory and inspectable by the eval harness (the latency metric reads from the span log). In production, replace the `SpanRecord` storage with an OTLP exporter — the `trace_span` context manager interface stays the same.

### Scenarios

| Index | Root Cause | Severity | Blast Radius |
|-------|-----------|----------|-------------|
| 0 | Latency spike on RTR-CORE-A1 (bad line card) | MEDIUM | SW-DIST-A1, SW-DIST-A2, FW-EDGE-A1, FW-EDGE-A2 |
| 1 | BGP session flapping on RTR-CORE-B1 | CRITICAL | SW-DIST-B1, SW-DIST-B2, FW-EDGE-B1 |
| 2 | Memory exhaustion on FW-EDGE-A1 | HIGH | (none — leaf node) |
