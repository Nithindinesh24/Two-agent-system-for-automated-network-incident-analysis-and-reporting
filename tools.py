"""
Simulated NOC monitoring tools.

In production these would be thin wrappers around Prometheus/Grafana APIs,
SNMP collectors, or a streaming pipeline (Kafka → Flink → here).

For the POC we generate realistic-looking failure scenarios with correlated
errors — because real outages are never a single device in isolation.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Optional

from models import ErrorType, NetworkError, ToolResponse


# -- Device topology (simplified) --
TOPOLOGY = {
    "RTR-CORE-A1": {"type": "router", "region": "us-east-1", "downstream": ["SW-DIST-A1", "SW-DIST-A2"]},
    "RTR-CORE-A2": {"type": "router", "region": "us-east-1", "downstream": ["SW-DIST-A3", "SW-DIST-A4"]},
    "RTR-CORE-B1": {"type": "router", "region": "us-west-2", "downstream": ["SW-DIST-B1", "SW-DIST-B2"]},
    "SW-DIST-A1": {"type": "switch", "region": "us-east-1", "downstream": ["FW-EDGE-A1"]},
    "SW-DIST-A2": {"type": "switch", "region": "us-east-1", "downstream": ["FW-EDGE-A2"]},
    "SW-DIST-A3": {"type": "switch", "region": "us-east-1", "downstream": []},
    "SW-DIST-A4": {"type": "switch", "region": "us-east-1", "downstream": []},
    "SW-DIST-B1": {"type": "switch", "region": "us-west-2", "downstream": ["FW-EDGE-B1"]},
    "SW-DIST-B2": {"type": "switch", "region": "us-west-2", "downstream": []},
    "FW-EDGE-A1": {"type": "firewall", "region": "us-east-1", "downstream": []},
    "FW-EDGE-A2": {"type": "firewall", "region": "us-east-1", "downstream": []},
    "FW-EDGE-B1": {"type": "firewall", "region": "us-west-2", "downstream": []},
}


# -- Failure scenarios --
# Each scenario is a callable that returns a list of correlated errors.
# The idea: a root cause on one device cascades into symptoms on others.


def _scenario_core_router_latency(now: datetime) -> list[NetworkError]:
    """
    Classic: a core router starts dropping packets due to a bad line card,
    causing latency spikes across its downstream path.
    """
    root = "RTR-CORE-A1"
    errors = [
        NetworkError(
            device_id=root,
            device_type="router",
            error_type=ErrorType.LATENCY,
            value=342.7,
            threshold=50.0,
            region="us-east-1",
            timestamp=now - timedelta(minutes=12),
            metadata={"interface": "GigabitEthernet0/0/1", "line_card": "LC-3"},
        ),
        NetworkError(
            device_id=root,
            device_type="router",
            error_type=ErrorType.PACKET_LOSS,
            value=8.3,
            threshold=1.0,
            region="us-east-1",
            timestamp=now - timedelta(minutes=11),
            metadata={"interface": "GigabitEthernet0/0/1"},
        ),
    ]
    # cascade: downstream switches see latency too
    for sw_id in TOPOLOGY[root]["downstream"]:
        errors.append(
            NetworkError(
                device_id=sw_id,
                device_type="switch",
                error_type=ErrorType.LATENCY,
                value=round(random.uniform(180, 290), 1),
                threshold=50.0,
                region=TOPOLOGY[sw_id]["region"],
                timestamp=now - timedelta(minutes=random.randint(8, 10)),
            )
        )
    return errors


def _scenario_bgp_flap(now: datetime) -> list[NetworkError]:
    """BGP session flapping on a west-coast router — usually a peer issue."""
    root = "RTR-CORE-B1"
    errors = [
        NetworkError(
            device_id=root,
            device_type="router",
            error_type=ErrorType.BGP_FLAP,
            value=14,  # flap count in last 5 min
            threshold=3,
            region="us-west-2",
            timestamp=now - timedelta(minutes=6),
            metadata={"peer_as": "AS64512", "neighbor": "10.0.3.1"},
        ),
        NetworkError(
            device_id=root,
            device_type="router",
            error_type=ErrorType.CPU_SPIKE,
            value=94.2,
            threshold=80.0,
            region="us-west-2",
            timestamp=now - timedelta(minutes=5),
            metadata={"process": "bgpd"},
        ),
    ]
    return errors


def _scenario_firewall_oom(now: datetime) -> list[NetworkError]:
    """Firewall running out of memory — connection table full."""
    errors = [
        NetworkError(
            device_id="FW-EDGE-A1",
            device_type="firewall",
            error_type=ErrorType.MEMORY_EXHAUSTION,
            value=97.8,
            threshold=85.0,
            region="us-east-1",
            timestamp=now - timedelta(minutes=3),
            metadata={"conn_table_size": 1_048_576, "conn_table_max": 1_048_576},
        ),
        NetworkError(
            device_id="FW-EDGE-A1",
            device_type="firewall",
            error_type=ErrorType.PACKET_LOSS,
            value=23.1,
            threshold=1.0,
            region="us-east-1",
            timestamp=now - timedelta(minutes=2),
            metadata={"reason": "conn_table_full"},
        ),
    ]
    return errors


_SCENARIOS = [
    _scenario_core_router_latency,
    _scenario_bgp_flap,
    _scenario_firewall_oom,
]


def fetch_network_errors(scenario_index: Optional[int] = None) -> ToolResponse:
    """
    Simulated tool call — acts like querying a monitoring backend.

    Args:
        scenario_index: Force a specific scenario (0-2). None = random.

    Returns:
        ToolResponse with the error payload.
    """
    now = datetime.now(timezone.utc)

    if scenario_index is not None:
        scenario_fn = _SCENARIOS[scenario_index % len(_SCENARIOS)]
    else:
        scenario_fn = random.choice(_SCENARIOS)

    errors = scenario_fn(now)
    total = len(TOPOLOGY)
    faulty = len({e.device_id for e in errors})

    return ToolResponse(
        errors=errors,
        healthy_devices=total - faulty,
        total_devices=total,
    )


# Quick sanity check if run directly
if __name__ == "__main__":
    import json
    resp = fetch_network_errors(scenario_index=0)
    print(json.dumps(resp.model_dump(mode="json"), indent=2, default=str))
