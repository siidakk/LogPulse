"""STAND-IN for Codex's common/features.py (owner: Codex).

Builds data/processed/windows.parquet from events.parquet so A's detectors can
run before Codex's real feature builder lands. Replace with Codex's version.

Run:  python -m common.features
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
EVENTS = ROOT / "data" / "processed" / "events.parquet"
WINDOWS = ROOT / "data" / "processed" / "windows.parquet"

ROLL_COLS = ["log_count", "error_count", "error_rate"]


def _robust_z(s: pd.Series, n: int = 30) -> pd.Series:
    """How far is this value from the median of the previous n windows,
    measured in MAD units (a spike-resistant version of standard deviation)."""
    prev = s.shift(1)
    med = prev.rolling(n, min_periods=5).median()
    mad = (prev - med).abs().rolling(n, min_periods=5).median()
    denom = 1.4826 * mad
    std = prev.rolling(n, min_periods=5).std()
    denom = denom.where(denom > 0, std)          # MAD can be 0 when values repeat
    z = (s - med) / denom.replace(0, np.nan)
    return z.fillna(0.0)


def _slope(s: pd.Series, n: int = 15) -> pd.Series:
    """Average change per window over the last n windows (is it trending up?)."""
    return s.diff().rolling(n, min_periods=2).mean().fillna(0.0)


def build_windows(events: pd.DataFrame) -> pd.DataFrame:
    ev = events.copy()
    ev["window_start"] = ev["ts"].dt.floor("min")
    ev["is_error"] = ev["level"].isin(["ERROR", "FATAL"])
    ev["is_warn"] = ev["level"].eq("WARN")
    ev["is_fatal"] = ev["level"].eq("FATAL")

    # A template is "new" in the window where it first appears for that source.
    first_seen = ev.groupby(["source", "template"])["window_start"].transform("min")
    ev["is_new_template"] = ev["window_start"].eq(first_seen)

    g = ev.groupby(["source", "service", "window_start"])
    w = g.agg(
        log_count=("message", "size"),
        error_count=("is_error", "sum"),
        warn_count=("is_warn", "sum"),
        fatal_count=("is_fatal", "sum"),
        unique_templates=("event_id", "nunique"),
        latency_p95_ms=("latency_ms", lambda x: x.quantile(0.95) if x.notna().any() else np.nan),
    ).reset_index()
    new_t = (
        ev[ev["is_new_template"]]
        .groupby(["source", "service", "window_start"])["template"].nunique()
        .rename("new_templates")
    )
    w = w.merge(new_t, on=["source", "service", "window_start"], how="left")
    w["new_templates"] = w["new_templates"].fillna(0).astype(int)
    w["error_rate"] = w["error_count"] / w["log_count"]

    # Only non-empty windows are kept (BGL's 2k sample spans 7 months).
    w = w.sort_values(["source", "service", "window_start"]).reset_index(drop=True)
    grp = w.groupby(["source", "service"], group_keys=False)
    for c in ROLL_COLS:
        w[f"{c}_roll_mean_15"] = grp[c].transform(lambda s: s.rolling(15, min_periods=1).mean())
        w[f"{c}_slope_15"] = grp[c].transform(_slope)
        w[f"{c}_z_30"] = grp[c].transform(_robust_z)
    return w


def main() -> None:
    events = pd.read_parquet(EVENTS)
    w = build_windows(events)
    WINDOWS.parent.mkdir(parents=True, exist_ok=True)
    w.to_parquet(WINDOWS, index=False)
    print(f"[features] {len(w):,} windows -> {WINDOWS.relative_to(ROOT)}")
    print(w.groupby("source").size().to_string())


if __name__ == "__main__":
    main()
