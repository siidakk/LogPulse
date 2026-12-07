"""STAND-IN for Codex's common/schemas.py (owner: Codex).

Only here so A's code runs before Codex's scaffold lands. When the real file
arrives, delete this one and keep Codex's version. Fields follow plan section 0.6.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

EVENT_COLUMNS = [
    "ts", "source", "service", "host", "level", "event_id", "template",
    "message", "error_code", "entity_id", "latency_ms", "label",
]

AnomalyType = Literal[
    "error_spike", "volume_spike", "new_template", "latency_spike",
    "cpu_high", "mem_high", "resource_trend", "benign_traffic_spike",
]
Detector = Literal["threshold", "zscore", "iforest", "template", "trend", "traffic"]


class Evidence(BaseModel):
    log_samples: list[str] = Field(default_factory=list)
    metrics: dict = Field(default_factory=dict)
    window: str = ""


class Anomaly(BaseModel):
    id: str
    source: str
    service: str
    ts_start: str
    ts_end: str
    type: AnomalyType
    severity: Literal["low", "med", "high"]
    score: float
    detector: Detector
    evidence: Evidence
    lead_time_min: Optional[float] = None
