"""Agent 2: Log Analysis / Anomaly (owner: A; metric + traffic detectors by Codex)

1. Run all detectors (A's log detectors + Codex's metric/traffic detectors)
2. Drop error/volume spikes that the traffic classifier calls benign
3. Merge back-to-back hits of the same service + type into one anomaly
4. Give each anomaly a severity
5. Attach evidence (real log lines, numbers, time window)
6. Validate against the shared contract and write outputs/anomalies.json

Run:  python -m agents.anomaly
"""
from __future__ import annotations

import json
import math
from typing import Any

import pandas as pd

from agents.detectors import logs as log_detectors
from common.io import PATHS, write_json
from common.schemas import Anomaly

MERGE_GAP = pd.Timedelta(minutes=2)   # hits closer than this are the same anomaly
LEAD_WINDOW_MIN = 120                 # an anomaly up to 2 h before a failure counts as an early warning
LEVEL_ORDER = {"FATAL": 0, "ERROR": 1, "WARN": 2, "INFO": 3, "DEBUG": 4}


def _num(v: Any) -> float | None:
    """Contract rule: evidence.metrics holds numbers only (no NaN, no text)."""
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)) and math.isfinite(v):
        return round(float(v), 4)
    return None


# ---------------------------------------------------------------------------
# Codex's detectors. They return contract Anomaly objects; we turn them into
# the same "hit" shape our log detectors use, so everything merges together.
# Missing or not-yet-written modules are skipped, so the pipeline never breaks.
# ---------------------------------------------------------------------------
def _anomaly_to_hit(a: Anomaly) -> dict:
    return {
        "source": a.source, "service": a.service,
        "window_start": pd.Timestamp(a.ts_start), "type": a.type,
        "detector": a.detector, "score": float(min(max(a.score, 0), 1)),
        "details": dict(a.evidence.metrics),
    }


def codex_hits(windows: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    metric, benign = [], []
    try:
        from agents.detectors import metrics
        metric = [_anomaly_to_hit(a) for a in metrics.detect(windows)]
    except (ImportError, AttributeError) as e:
        print(f"[anomaly] metric detectors unavailable ({e.__class__.__name__}), skipping")
    try:
        from agents.detectors import traffic
        classify = getattr(traffic, "classify", None)
        if classify is None:
            raise AttributeError("traffic.classify")
        benign = [_anomaly_to_hit(a) if isinstance(a, Anomaly) else a for a in classify(windows)]
    except (ImportError, AttributeError) as e:
        print(f"[anomaly] traffic classifier unavailable ({e.__class__.__name__}), skipping")
    return metric, benign


MINUTE = pd.Timedelta(minutes=1)
RESOURCE_TYPES = {"cpu_high", "mem_high", "latency_spike"}


def _explained_by_traffic(h: dict) -> bool:
    """Signals that more traffic naturally causes: busier logs, a few more errors,
    and CPU wobbling up (but not a hard CPU threshold breach or a trend)."""
    return (h["type"] in ("error_spike", "volume_spike")
            or (h["type"] == "cpu_high" and h["detector"] == "zscore")
            or h["detector"] == "iforest")


def drop_benign(hits: list[dict], benign: list[dict]) -> list[dict]:
    """If a spike is just more traffic with healthy errors/latency, it is not a problem.
    A 2-minute margin covers the ramp up and down at the edges of the spike."""
    keys = set()
    for b in benign:
        t = pd.Timestamp(b["window_start"])
        for d in range(-2, 3):
            keys.add((b["source"], b["service"], t + d * MINUTE))
    return [h for h in hits
            if not (_explained_by_traffic(h)
                    and (h["source"], h["service"], pd.Timestamp(h["window_start"])) in keys)]


def drop_noise(hits: list[dict]) -> list[dict]:
    """Z-score alone is jumpy on noisy metrics. Keep a z-score hit only if it is
    confirmed: it lasts 2+ minutes, or another detector flags the same service
    within 2 minutes. Low CPU / memory / latency (negative z) is not a problem."""
    def key_min(h: dict) -> pd.Timestamp:
        return pd.Timestamp(h["window_start"]).floor("min")

    z_keys = {(h["source"], h["service"], h["type"], key_min(h)) for h in hits if h["detector"] == "zscore"}
    other = {(h["source"], h["service"], key_min(h)) for h in hits if h["detector"] != "zscore"}
    kept = []
    for h in hits:
        if h["detector"] != "zscore":
            kept.append(h)
            continue
        z = h["details"].get("z")
        if h["type"] in RESOURCE_TYPES and z is not None and z < 0:
            continue
        t, s, svc, typ = key_min(h), h["source"], h["service"], h["type"]
        persists = any((s, svc, typ, t + d) in z_keys for d in (-MINUTE, MINUTE))
        confirmed = any((s, svc, t + d * MINUTE) in other for d in range(-2, 3))
        if persists or confirmed:
            kept.append(h)
    return kept


def merge_hits(hits: list[dict]) -> list[dict]:
    """Same source + service + type, and close in time -> one anomaly."""
    if not hits:
        return []
    df = pd.DataFrame(hits)
    df["window_start"] = pd.to_datetime(df["window_start"], utc=True)
    df = df.sort_values(["source", "service", "type", "window_start"])
    groups = []
    for _, g in df.groupby(["source", "service", "type"], sort=False):
        new_group = g["window_start"].diff().gt(MERGE_GAP).cumsum()
        for _, part in g.groupby(new_group):
            best = part.loc[part["score"].idxmax()]
            groups.append({
                "source": best["source"], "service": best["service"], "type": best["type"],
                "ts_start": part["window_start"].min(),
                "ts_end": part["window_start"].max() + pd.Timedelta(minutes=1),
                "score": float(part["score"].max()),
                "detector": best["detector"],                      # the strongest detector
                "detectors_fired": sorted(part["detector"].unique().tolist()),
                "details": best["details"],
            })
    return groups


def severity(a: dict, fatal_in_window: bool, error_count: int = 0) -> str:
    n = len(a["detectors_fired"])
    # Isolation Forest alone only says "unusual", not "broken": without errors, cap it at med.
    if a["detectors_fired"] == ["iforest"] and error_count == 0 and not fatal_in_window:
        return "med" if a["score"] >= 0.6 else "low"
    if fatal_in_window or n >= 3 or a["score"] >= 0.85:
        return "high"
    if n >= 2 or a["score"] >= 0.6:
        return "med"
    return "low"


def _flatten(details: dict) -> dict[str, float | None]:
    """Keep numeric detector details; nested dicts (e.g. iforest's top features) are flattened."""
    out: dict[str, float | None] = {}
    for k, v in details.items():
        if isinstance(v, dict):
            for kk, vv in v.items():
                if _num(vv) is not None:
                    out[f"{k}.{kk}"] = _num(vv)
        elif _num(v) is not None:
            out[k] = _num(v)
    return out


def evidence(a: dict, events: pd.DataFrame, windows: pd.DataFrame) -> tuple[dict, bool]:
    ev = events[(events["source"] == a["source"]) & (events["service"] == a["service"])
                & (events["ts"] >= a["ts_start"]) & (events["ts"] < a["ts_end"])]
    ev = ev.assign(_o=ev["level"].map(LEVEL_ORDER)).sort_values(["_o", "ts"])
    samples = [f"{r.ts:%Y-%m-%d %H:%M:%S} {r.level} {r.message[:300]}" for r in ev.head(5).itertuples()]
    win = windows[(windows["source"] == a["source"]) & (windows["service"] == a["service"])
                  & (windows["window_start"] >= a["ts_start"]) & (windows["window_start"] < a["ts_end"])]
    logs, errs = int(win["log_count"].sum()), int(win["error_count"].sum())
    metrics: dict[str, float | None] = {
        "log_count": logs, "error_count": errs,
        "fatal_count": int(win["fatal_count"].sum()),
        "error_rate": round(errs / max(logs, 1), 3),
        "n_detectors": len(a["detectors_fired"]),
    }
    for d in a["detectors_fired"]:
        metrics[f"detector.{d}"] = 1.0                 # which detectors agreed
    for col in ("latency_p95_ms", "cpu_pct", "mem_pct", "req_rate"):
        if col in win and win[col].notna().any():
            metrics[col] = _num(float(win[col].max()))
    metrics.update(_flatten(a["details"]))
    window = f"{a['ts_start']:%Y-%m-%d %H:%M} -> {a['ts_end']:%H:%M} UTC"
    return {"log_samples": samples, "metrics": metrics, "window": window}, metrics["fatal_count"] > 0


def add_lead_times(anoms: list[dict]) -> None:
    """For synthetic scenarios with a known failure time: minutes we warned early."""
    path = PATHS["raw"] / "synthetic" / "incident_truth.json"
    if not path.exists():
        return
    truth = json.loads(path.read_text(encoding="utf-8"))
    scenarios = truth if isinstance(truth, list) else truth.get("scenarios", [])
    for sc in scenarios:
        if not sc.get("failure_ts") or sc.get("is_incident") is False:
            continue
        fail = pd.to_datetime(sc["failure_ts"], utc=True)
        # Only anomalies inside the scenario's own window count (5 min slack for breadcrumbs).
        start = (pd.to_datetime(sc["start_ts"], utc=True) - pd.Timedelta(minutes=5)
                 if sc.get("start_ts") else fail - pd.Timedelta(minutes=LEAD_WINDOW_MIN))
        services = set(sc.get("affected_services") or []) | {sc.get("root_service")}
        for a in anoms:
            if a["source"] == "synthetic" and a["service"] in services and a["type"] != "benign_traffic_spike":
                t = pd.Timestamp(a["ts_start"])
                lead = (fail - t).total_seconds() / 60
                if start <= t <= fail and lead <= LEAD_WINDOW_MIN:
                    a["lead_time_min"] = round(lead, 1)


def run() -> list[dict]:
    events = pd.read_parquet(PATHS["events"])
    if PATHS["windows"].exists():
        windows = pd.read_parquet(PATHS["windows"])
    else:
        from common.features import build_windows
        windows = build_windows(events)
    windows["window_start"] = pd.to_datetime(windows["window_start"], utc=True)

    hits = log_detectors.run_all(windows, events)
    metric, benign = codex_hits(windows)
    print(f"[anomaly] log hits: {len(hits)}  metric hits: {len(metric)}  benign windows: {len(benign)}")
    hits = drop_benign(hits + metric, benign)
    before = len(hits)
    hits = drop_noise(hits)
    print(f"[anomaly] dropped {before - len(hits)} unconfirmed z-score hits")

    merged = merge_hits(hits) + merge_hits(benign)   # benign ones are kept for the UI, low severity
    out = []
    for a in sorted(merged, key=lambda x: (x["source"], x["ts_start"])):
        ev, has_fatal = evidence(a, events, windows)
        sev = ("low" if a["type"] == "benign_traffic_spike"
               else severity(a, has_fatal, int(ev["metrics"]["error_count"])))
        out.append({
            "id": "", "source": a["source"], "service": a["service"],
            "ts_start": a["ts_start"].isoformat(), "ts_end": a["ts_end"].isoformat(),
            "type": a["type"], "severity": sev, "score": round(a["score"], 3),
            "detector": a["detector"], "evidence": ev, "lead_time_min": None,
        })
    for i, a in enumerate(out, 1):
        a["id"] = f"ANOM-{i:04d}"
    add_lead_times(out)
    return out


def main() -> None:
    anoms = run()
    write_json("anomalies", anoms, Anomaly)       # validates every row against the contract
    df = pd.DataFrame(anoms)
    print(f"[anomaly] wrote {len(anoms)} anomalies -> outputs/anomalies.json")
    if not df.empty:
        print(pd.crosstab(df["source"], df["type"]).to_string())
        print(pd.crosstab(df["source"], df["severity"]).to_string())


if __name__ == "__main__":
    main()
