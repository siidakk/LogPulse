"""Shared JSON contracts from Plan 3, section 0.6."""

from pathlib import Path
from typing import Annotated, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

Source = Literal["hdfs", "bgl", "openstack", "synthetic"]
Probability = Annotated[float, Field(ge=0, le=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Evidence(Contract):
    log_samples: list[str]
    metrics: dict[str, float | None]
    window: str


class Anomaly(Contract):
    id: str
    source: Source
    service: str
    ts_start: AwareDatetime
    ts_end: AwareDatetime
    type: Literal[
        "error_spike", "volume_spike", "new_template", "latency_spike",
        "cpu_high", "mem_high", "resource_trend", "benign_traffic_spike",
    ]
    severity: Literal["low", "med", "high"]
    score: float
    detector: Literal["threshold", "zscore", "iforest", "template", "trend", "traffic"]
    evidence: Evidence
    lead_time_min: float | None


class TimelineItem(Contract):
    ts: AwareDatetime
    service: str
    event: str
    ref: str


class GraphNode(Contract):
    id: str
    type: str
    label: str


class GraphEdge(Contract):
    src: str
    dst: str
    kind: str
    weight: float


class Graph(Contract):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class Incident(Contract):
    incident_id: str
    source: Source
    ts_start: AwareDatetime
    ts_end: AwareDatetime
    root_service: str
    root_cause_hypothesis: str
    affected_services: list[str]
    anomaly_ids: list[str]
    timeline: list[TimelineItem]
    graph: Graph
    confidence: Probability


class Factor(Contract):
    feature: str
    value: float
    contribution: float


class Prediction(Contract):
    source: Source
    service: str
    as_of: AwareDatetime
    risk_score: Probability
    risk_level: Literal["High", "Medium", "Low"]
    predicted_failure_type: Literal[
        "memory_exhaustion", "cpu_saturation", "error_cascade",
        "latency_degradation", "hardware_fault", "storage_replication",
    ]
    eta_minutes: float | None
    top_factors: list[Factor]
    confidence: Probability


class Recommendation(Contract):
    id: str
    target: str
    action: str
    steps: list[str]
    rationale: str
    evidence_refs: list[str]
    confidence: Probability
    expected_impact: str
    est_recovery_min: float | None
    priority: int


Model = TypeVar("Model", bound=BaseModel)


def validate_file(path: str | Path, model: type[Model]) -> list[Model]:
    """Parse a whole JSON array or raise a validation error with the row index."""
    return TypeAdapter(list[model]).validate_json(Path(path).read_bytes())


MODELS = {
    "anomalies": Anomaly,
    "incidents": Incident,
    "predictions": Prediction,
    "recommendations": Recommendation,
}


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description="Validate LogSentinel JSON files in a directory")
    parser.add_argument("directory", type=Path, nargs="?", default=Path("tests/fixtures"))
    directory = parser.parse_args().directory
    for name, model in MODELS.items():
        path = directory / f"{name}.json"
        print(f"{name}: {len(validate_file(path, model))} valid")
