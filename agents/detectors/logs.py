"""Log anomaly detectors (owner: A). Part of Agent 2: Log Analysis.

Four detectors, from simple to smart. Each returns a list of "hits":
    {source, service, window_start, type, detector, score (0-1), details}
agents/anomaly.py merges the hits into final anomalies.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

THRESHOLD_MIN_RATE = 0.05      # at least 5% of lines in the minute are errors
THRESHOLD_MULT = 3.0           # ... and at least 3x the service's normal error rate
Z_LIMIT = 3.0                  # more than 3 "normal wobbles" away from typical
VOLUME_Z_LIMIT = 4.0           # log volume is naturally bursty, so it needs a bigger jump
MIN_ERRORS = 2                 # one stray error line is not a spike (unless it is FATAL)
IFOREST_CONTAMINATION = 0.02   # flag the 2% most isolated windows
NEW_TEMPLATE_WARMUP = 0.20     # templates first seen after the first 20% of time are "new"
RARE_TEMPLATE_FREQ = 0.001     # or seen in < 0.1% of a source's lines

IFOREST_FEATURES = ["log_count", "error_count", "warn_count", "fatal_count",
                    "error_rate", "unique_templates", "new_templates"]
ERROR_FEATURES = {"error_count", "fatal_count", "error_rate", "warn_count"}


def _hit(row: pd.Series, type_: str, detector: str, score: float, details: dict) -> dict:
    return {
        "source": row["source"], "service": row["service"], "window_start": row["window_start"],
        "type": type_, "detector": detector, "score": float(np.clip(score, 0, 1)),
        "details": details,
    }


def baselines(windows: pd.DataFrame) -> pd.DataFrame:
    """What 'normal' looks like per service: median and p95 per minute."""
    g = windows[windows["log_count"] > 0].groupby(["source", "service"])
    b = g.agg(
        windows=("log_count", "size"),
        log_count_median=("log_count", "median"),
        log_count_p95=("log_count", lambda x: x.quantile(0.95)),
        error_rate_median=("error_rate", "median"),
        error_rate_p95=("error_rate", lambda x: x.quantile(0.95)),
    )
    if "latency_p95_ms" in windows:
        b["latency_p95_median_ms"] = g["latency_p95_ms"].median()
    return b.reset_index()


# --- 1. Threshold ----------------------------------------------------------
def detect_threshold(windows: pd.DataFrame) -> list[dict]:
    """error_rate > max(5%, 3 x the service's median error rate) -> error_spike."""
    active_rate = windows["error_rate"].where(windows["log_count"] > 0)
    base = active_rate.groupby([windows["source"], windows["service"]]).transform("median").fillna(0)
    limit = np.maximum(THRESHOLD_MIN_RATE, THRESHOLD_MULT * base)
    hits = []
    enough = (windows["error_count"] >= MIN_ERRORS) | (windows["fatal_count"] > 0)
    for idx in windows.index[(windows["error_rate"] > limit) & enough]:
        r = windows.loc[idx]
        score = 0.5 + 0.5 * min(1.0, (r["error_rate"] - limit[idx]) / max(limit[idx], 1e-9))
        hits.append(_hit(r, "error_spike", "threshold", score, {
            "error_rate": round(float(r["error_rate"]), 3),
            "limit": round(float(limit[idx]), 3),
            "baseline_error_rate": round(float(base[idx]), 3),
            "error_count": int(r["error_count"]), "log_count": int(r["log_count"]),
        }))
    return hits


# --- 2. Statistical: robust z-score ---------------------------------------
def detect_zscore(windows: pd.DataFrame) -> list[dict]:
    """|z| > 3 on log volume -> volume_spike; z > 3 on errors -> error_spike.
    z is computed against the previous 30 windows using median/MAD (see common/features.py)."""
    hits = []
    checks = [("log_count", "volume_spike", True, VOLUME_Z_LIMIT),
              ("error_count", "error_spike", False, Z_LIMIT)]
    for col, type_, two_sided, lim in checks:
        z = windows[f"{col}_z_30"]
        mask = z.abs() > lim if two_sided else z > lim
        for idx in windows.index[mask]:
            r = windows.loc[idx]
            hits.append(_hit(r, type_, "zscore", min(1.0, abs(z[idx]) / 10), {
                "feature": col, "value": float(r[col]), "z": round(float(z[idx]), 2),
                "rolling_mean_15": round(float(r[f"{col}_roll_mean_15"]), 2),
            }))
    return hits


# --- 3. Machine learning: Isolation Forest --------------------------------
def detect_iforest(windows: pd.DataFrame) -> list[dict]:
    """Per source, an Isolation Forest looks at all window features together.
    Points that are isolated in very few random splits are unusual."""
    hits = []
    active = windows[windows["log_count"] > 0]          # skip gap-filled quiet minutes
    for source, w in active.groupby("source"):
        if len(w) < 30:
            continue
        X = w[IFOREST_FEATURES].astype(float).fillna(0)
        model = IsolationForest(contamination=IFOREST_CONTAMINATION, random_state=42, n_estimators=200)
        pred = model.fit_predict(X)
        raw = -model.score_samples(X)                         # higher = more anomalous
        rank = pd.Series(raw, index=w.index).rank(pct=True)   # 0..1
        # Which features deviate most? Robust z of each feature vs the source median.
        med = X.median()
        mad = (X - med).abs().median().replace(0, np.nan)
        dev = ((X - med) / (1.4826 * mad)).fillna((X - med) / (X.std().replace(0, 1)))
        for idx in w.index[pred == -1]:
            top = dev.loc[idx].abs().sort_values(ascending=False).head(3)
            top_feats = {f: float(X.loc[idx, f]) for f in top.index}
            lead = top.index[0]
            type_ = ("error_spike" if lead in ERROR_FEATURES
                     else "new_template" if lead in ("new_templates", "unique_templates")
                     else "volume_spike")
            hits.append(_hit(w.loc[idx], type_, "iforest", float(rank[idx]),
                             {"top_deviating_features": top_feats}))
    return hits


# --- 4. New / rare templates ----------------------------------------------
def detect_templates(events: pd.DataFrame) -> list[dict]:
    """A WARN-or-worse message type that first appears after the warm-up period
    (first 20% of the timeline), or that is very rare, is suspicious."""
    hits = []
    for source, ev in events.groupby("source"):
        t0, t1 = ev["ts"].min(), ev["ts"].max()
        warmup_end = t0 + (t1 - t0) * NEW_TEMPLATE_WARMUP
        freq = ev["event_id"].value_counts(normalize=True)
        first_seen = ev.groupby("event_id")["ts"].min()
        bad = ev[ev["level"].isin(["WARN", "ERROR", "FATAL"])]
        for (service, eid), grp in bad.groupby(["service", "event_id"]):
            is_new = first_seen[eid] > warmup_end
            is_rare = freq[eid] < RARE_TEMPLATE_FREQ
            if not (is_new or is_rare):
                continue
            first = grp.sort_values("ts").iloc[0]
            worst = grp["level"].isin(["ERROR", "FATAL"]).any()
            score = 0.6 + 0.2 * worst + 0.2 * (is_new and is_rare)
            row = pd.Series({"source": source, "service": service,
                             "window_start": first["ts"].floor("min")})
            hits.append(_hit(row, "new_template", "template", score, {
                "template": first["template"], "event_id": eid,
                "reason": "new after warm-up" if is_new else "rare",
                "occurrences": int(len(grp)), "frequency": round(float(freq[eid]), 5),
            }))
    return hits


def run_all(windows: pd.DataFrame, events: pd.DataFrame) -> list[dict]:
    return (detect_threshold(windows) + detect_zscore(windows)
            + detect_iforest(windows) + detect_templates(events))
