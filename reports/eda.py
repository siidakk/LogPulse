"""EDA helpers (owner: A). Shared by the Data Explorer page and the Day 1 report,
so both always show the same numbers.
"""
from __future__ import annotations

import pandas as pd

RISKY = r"restart|timeout|timed out|refused|OOM|out of memory|killed|exception"


def source_summary(events: pd.DataFrame) -> pd.DataFrame:
    g = events.groupby("source")
    s = g.agg(
        lines=("message", "size"),
        services=("service", "nunique"),
        templates=("event_id", "nunique"),
        start=("ts", "min"),
        end=("ts", "max"),
        error_pct=("level", lambda x: round(100 * x.isin(["ERROR", "FATAL"]).mean(), 1)),
        labelled_alerts=("label", lambda x: int((x == 1).sum()) if x.notna().any() else None),
    )
    return s.reset_index()


def level_mix(events: pd.DataFrame, source: str) -> pd.DataFrame:
    ev = events[events["source"] == source]
    order = ["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
    c = ev["level"].value_counts().reindex(order).dropna().astype(int)
    return c.rename_axis("level").reset_index(name="count")


def top_templates(events: pd.DataFrame, source: str, n: int = 10, errors_only: bool = False) -> pd.DataFrame:
    ev = events[events["source"] == source]
    if errors_only:
        ev = ev[ev["level"].isin(["WARN", "ERROR", "FATAL"])]
    t = (ev.groupby(["event_id", "template"])
           .agg(count=("message", "size"), level=("level", lambda x: x.mode().iat[0]),
                services=("service", lambda x: ", ".join(sorted(x.unique())[:3])))
           .reset_index().sort_values("count", ascending=False).head(n))
    t["share_pct"] = (100 * t["count"] / max(len(ev), 1)).round(1)
    return t[["event_id", "template", "level", "count", "share_pct", "services"]]


def risky_keyword_counts(events: pd.DataFrame) -> pd.DataFrame:
    ev = events.assign(kw=events["message"].str.extract(f"({RISKY})", flags=2, expand=False).str.lower())
    ev = ev.dropna(subset=["kw"])
    if ev.empty:
        return pd.DataFrame(columns=["source", "keyword", "count"])
    return ev.groupby(["source", "kw"]).size().rename("count").reset_index().rename(columns={"kw": "keyword"})


def service_baselines(windows: pd.DataFrame) -> pd.DataFrame:
    """Median = a typical active minute. p95 = a busy-but-normal minute."""
    windows = windows[windows["log_count"] > 0]          # ignore gap-filled quiet minutes
    g = windows.groupby(["source", "service"])
    b = g.agg(
        active_minutes=("log_count", "size"),
        lines_per_min_median=("log_count", "median"),
        lines_per_min_p95=("log_count", lambda x: x.quantile(0.95)),
        error_rate_median=("error_rate", "median"),
        error_rate_p95=("error_rate", lambda x: x.quantile(0.95)),
    )
    # Latency, CPU, memory and request rate, where the source has them (synthetic does).
    for col, name in [("latency_p95_ms", "latency_ms"), ("cpu_pct", "cpu_pct"),
                      ("mem_pct", "mem_pct"), ("req_rate", "req_per_min")]:
        if col in windows and windows[col].notna().any():
            m = windows.dropna(subset=[col]).groupby(["source", "service"])[col]
            b[f"{name}_median"] = m.median()
            b[f"{name}_p95"] = m.quantile(0.95)
    b = b.round(3).reset_index()
    return b.dropna(axis=1, how="all")
