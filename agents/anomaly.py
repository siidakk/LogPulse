"""Agent 2: Log Analysis / Anomaly (owner: A; metric + traffic detectors by Codex)

1. Run all detectors (A's log detectors + Codex's metric/traffic detectors if present)
2. Drop error/volume spikes that the traffic classifier calls benign
3. Merge back-to-back hits of the same service + type into one anomaly
4. Give each anomaly a severity
5. Attach evidence (real log lines, numbers, time window)
6. Write outputs/anomalies.json

Run:  python -m agents.anomaly
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from agents.detectors import logs as log_detectors
from common.schemas import Anomaly

ROOT = Path(__file__).resolve().parents[1]
EVENTS = ROOT / "data" / "processed" / "events.parquet"
WINDOWS = ROOT / "data" / "processed" / "windows.parquet"
TRUTH = ROOT / "data" / "raw" / "synthetic" / "incident_truth.json"
OUT = ROOT / "outputs" / "anomalies.json"

MERGE_GAP = pd.Timedelta(minutes=2)   # hits closer than this are the same anomaly
LEVEL_ORDER = {"FATAL": 0, "ERROR": 1, "WARN": 2, "INFO": 3, "DEBUG": 4}


# ---------------------------------------------------------------------------
# Codex's detectors are optional: the pipeline still runs without them.
# Expected interface (agreed with Codex):
#   agents.detectors.metrics.detect(windows) -> list[hit dict]   (same shape as logs.py)
#   agents.detectors.traffic.classify(windows) -> list[hit dict] with type="benign_traffic_spike"
# ---------------------------------------------------------------------------
def codex_hits(windows: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    metric, benign = [], []
    try:
        from agents.detectors import metrics  # type: ignore
        metric = metrics.detect(windows)
    except ImportError:
        print("[anomaly] metric detectors not available yet (Codex), skipping")
    try:
        from agents.detectors import traffic  # type: ignore
        benign = traffic.classify(windows)
    except ImportError:
        print("[anomaly] traffic classifier not available yet (Codex), skipping")
    return metric, benign


def drop_benign(hits: list[dict], benign: list[dict]) -> list[dict]:
    """If a spike is just more traffic with a flat error %, it is not a problem."""
    keys = {(b["source"], b["service"], pd.Timestamp(b["window_start"])) for b in benign}
    return [h for h in hits
            if not (h["type"] in ("error_spike", "volume_spike")
                    and (h["source"], h["service"], pd.Timestamp(h["window_start"])) in keys)]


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


def severity(a: dict, fatal_in_window: bool) -> str:
    n = len(a["detectors_fired"])
    if fatal_in_window or n >= 3 or a["score"] >= 0.85:
        return "high"
    if n >= 2 or a["score"] >= 0.6:
        return "med"
    return "low"


def evidence(a: dict, events: pd.DataFrame, windows: pd.DataFrame) -> tuple[dict, bool]:
    ev = events[(events["source"] == a["source"]) & (events["service"] == a["service"])
                & (events["ts"] >= a["ts_start"]) & (events["ts"] < a["ts_end"])]
    ev = ev.assign(_o=ev["level"].map(LEVEL_ORDER)).sort_values(["_o", "ts"])
    samples = [f"{r.ts:%Y-%m-%d %H:%M:%S} {r.level} {r.message[:300]}" for r in ev.head(5).itertuples()]
    win = windows[(windows["source"] == a["source"]) & (windows["service"] == a["service"])
                  & (windows["window_start"] >= a["ts_start"]) & (windows["window_start"] < a["ts_end"])]
    metrics = {
        "log_count": int(win["log_count"].sum()),
        "error_count": int(win["error_count"].sum()),
        "fatal_count": int(win["fatal_count"].sum()),
        "error_rate": round(float(win["error_count"].sum() / max(win["log_count"].sum(), 1)), 3),
        "detectors_fired": a["detectors_fired"],
        "detector_details": a["details"],
    }
    if "latency_p95_ms" in win and win["latency_p95_ms"].notna().any():
        metrics["latency_p95_ms"] = round(float(win["latency_p95_ms"].max()), 1)
    window = f"{a['ts_start']:%Y-%m-%d %H:%M} -> {a['ts_end']:%H:%M} UTC"
    return {"log_samples": samples, "metrics": metrics, "window": window}, metrics["fatal_count"] > 0


def add_lead_times(anoms: list[dict]) -> None:
    """For synthetic scenarios with a known failure time: minutes we warned early."""
    if not TRUTH.exists():
        return
    truth = json.loads(TRUTH.read_text())
    scenarios = truth if isinstance(truth, list) else truth.get("scenarios", [])
    for sc in scenarios:
        if not sc.get("failure_ts"):
            continue
        fail = pd.Timestamp(sc["failure_ts"], tz="UTC") if pd.Timestamp(sc["failure_ts"]).tzinfo is None \
            else pd.Timestamp(sc["failure_ts"])
        services = set(sc.get("affected_services", [])) | {sc.get("root_service")}
        for a in anoms:
            if a["source"] == "synthetic" and a["service"] in services:
                lead = (fail - pd.Timestamp(a["ts_start"])).total_seconds() / 60
                if 0 <= lead <= 120:
                    a["lead_time_min"] = round(lead, 1)


def run() -> list[dict]:
    events = pd.read_parquet(EVENTS)
    if WINDOWS.exists():
        windows = pd.read_parquet(WINDOWS)
    else:
        from common.features import build_windows
        windows = build_windows(events)
    windows["window_start"] = pd.to_datetime(windows["window_start"], utc=True)

    hits = log_detectors.run_all(windows, events)
    metric, benign = codex_hits(windows)
    hits = drop_benign(hits + metric, benign)
    print(f"[anomaly] raw hits: {len(hits)}  (benign traffic windows: {len(benign)})")

    merged = merge_hits(hits) + merge_hits(benign)   # benign ones are kept for the UI, low severity
    out = []
    for a in sorted(merged, key=lambda x: (x["source"], x["ts_start"])):
        ev, has_fatal = evidence(a, events, windows)
        sev = "low" if a["type"] == "benign_traffic_spike" else severity(a, has_fatal)
        out.append({
            "id": "", "source": a["source"], "service": a["service"],
            "ts_start": a["ts_start"].isoformat(), "ts_end": a["ts_end"].isoformat(),
            "type": a["type"], "severity": sev, "score": round(a["score"], 3),
            "detector": a["detector"], "evidence": ev, "lead_time_min": None,
        })
    for i, a in enumerate(out, 1):
        a["id"] = f"ANOM-{i:04d}"
    add_lead_times(out)
    return [Anomaly(**a).model_dump() for a in out]   # validate against the contract


def main() -> None:
    anoms = run()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(anoms, indent=2, default=str))
    df = pd.DataFrame(anoms)
    print(f"[anomaly] wrote {len(anoms)} anomalies -> {OUT.relative_to(ROOT)}")
    if not df.empty:
        print(pd.crosstab(df["source"], df["type"]).to_string())
        print(pd.crosstab(df["source"], df["severity"]).to_string())


if __name__ == "__main__":
    main()
