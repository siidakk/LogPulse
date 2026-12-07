"""C3 metric signals. The anomaly merger owns outputs/anomalies.json."""

import json
from collections import defaultdict
from math import isfinite
from typing import Any

import pandas as pd

from common.io import PATHS, read_windows
from common.schemas import Anomaly, Evidence

TYPES = {"cpu_pct": "cpu_high", "mem_pct": "mem_high", "latency_p95_ms": "latency_spike"}
SLOPES = {"cpu_pct": 1.0, "mem_pct": 0.5}
MINUTE = pd.Timedelta(minutes=1)


def _failures() -> dict[tuple[str, str], list[pd.Timestamp]]:
    path = PATHS["raw"] / "synthetic" / "incident_truth.json"
    result = defaultdict(list)
    if not path.is_file():
        return result
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("scenarios", data.get("incidents", [data]))
    for item in data:
        if not item.get("is_incident", True) or not item.get("failure_ts"):
            continue
        services = item.get("affected_services", []) or []
        targets = {item.get("service"), item.get("root_service"), *services}
        for service in targets - {None}:
            key = (item.get("source", "synthetic"), service)
            result[key].append(pd.to_datetime(item["failure_ts"], utc=True))
    return result


def _number(value: Any) -> float | None:
    return float(value) if pd.notna(value) and isfinite(value) else None


def _signals(rows: pd.DataFrame, failures: list[pd.Timestamp]) -> list[Anomaly]:
    """Evaluate one sorted service timeline without reading or writing files."""
    signals = []
    times = rows["window_start"]
    for metric, kind in TYPES.items():
        values = rows[metric]
        if not values.notna().any():
            continue
        z = rows[f"{metric}_z_30"]
        slope = rows[f"{metric}_slope_15"]
        baseline = values.shift().rolling(30, min_periods=1).median()
        limit = 3 * baseline.where(baseline > 0) if metric == "latency_p95_ms" else 90
        masks = {"threshold": values > limit, "zscore": z.abs() > 3}
        if metric in SLOPES:
            rising = (slope > SLOPES[metric]) & values.notna()
            # A missing minute breaks a run even if both neighboring slopes are high.
            reset = ~rising.fillna(False) | times.diff().ne(MINUTE)
            streak = rising.fillna(False).groupby(reset.cumsum()).cumsum()
            masks["trend"] = streak >= 10

        for detector, mask in masks.items():
            for i in rows.index[mask.fillna(False) & values.notna()]:
                start = times.at[i]
                end = start + MINUTE
                source, service = rows.at[i, "source"], rows.at[i, "service"]
                lead = min(((t - start) / MINUTE for t in failures if t >= start), default=None)
                evidence = {
                    metric: _number(values.at[i]), "baseline": _number(baseline.at[i]),
                    "z": _number(z.at[i]), "slope": _number(slope.at[i]),
                }
                signals.append(Anomaly(
                    id=f"metric:{source}:{service}:{start.isoformat()}:{metric}:{detector}",
                    source=source, service=service, ts_start=start, ts_end=end,
                    type="resource_trend" if detector == "trend" else kind,
                    severity="med" if detector == "zscore" else "high",
                    score=0.75 if detector == "zscore" else 0.9,
                    detector=detector, lead_time_min=lead,
                    evidence=Evidence(log_samples=[], metrics=evidence,
                                      window=f"{start.isoformat()}/{end.isoformat()}"),
                ))
    return signals


def detect(windows: pd.DataFrame) -> list[Anomaly]:
    """Return signals without modifying the input or writing merged output."""
    failures = _failures()
    signals = []
    for key, rows in windows.groupby(["source", "service"], observed=True):
        if rows[list(TYPES)].isna().all().all():
            continue
        ordered = rows.sort_values("window_start").reset_index(drop=True)
        signals.extend(_signals(ordered, failures.get(key, [])))
    return sorted(signals, key=lambda a: (a.ts_start, a.id))


if __name__ == "__main__":
    from collections import Counter

    results = detect(read_windows())
    print(f"{len(results)} metric signals", dict(Counter(a.type for a in results)))
