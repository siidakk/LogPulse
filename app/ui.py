"""Shared dashboard helpers (owner: Claude Pro B). Used by every page in app/pages/.

Usage in a page:
    import ui
    ui.setup_page("Anomalies", "🚨")
    source = ui.sidebar()                # data-mode toggle + source selector, returns selected source
    anomalies = ui.load_df("anomalies")  # DataFrame (empty if file missing)
    ui.kpi_row({"Anomalies": len(anomalies)})

Data locations
    mode "outputs":  data/processed/*.parquet  +  outputs/*.json|md
    mode "fixtures": tests/fixtures/*  (override with env LOGSENTINEL_FIXTURES_DIR)
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # let pages import agents.*, common.*, pipeline
    sys.path.insert(0, str(ROOT))

PROCESSED = ROOT / "data" / "processed"
OUTPUTS = ROOT / "outputs"
FIXTURES = Path(os.environ.get("LOGSENTINEL_FIXTURES_DIR", ROOT / "tests" / "fixtures"))
SYNTHETIC_RAW = ROOT / "data" / "raw" / "synthetic"

# name -> (filename, owner) ; parquet live in data/processed, the rest in outputs/
FILES: dict[str, tuple[str, str]] = {
    "events": ("events.parquet", "A"),
    "metrics": ("metrics.parquet", "B/A"),
    "windows": ("windows.parquet", "Codex"),
    "anomalies": ("anomalies.json", "A + Codex"),
    "incidents": ("incidents.json", "A"),
    "predictions": ("predictions.json", "Codex"),
    "recommendations": ("recommendations.json", "Codex"),
    "day1_report": ("day1_report.md", "A"),
}

# ---------------------------------------------------------------- palette (dataviz reference palette)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER_GRAY = "#9c9c9c"
STATUS = {"good": "#0aac23", "warning": "#fbb315", "serious": "#f18a59", "critical": "#dc3c3d"}
SEVERITY = {  # severity -> (status colour, icon, label)
    "high": (STATUS["critical"], "🔴", "High"),
    "med": (STATUS["serious"], "🟠", "Medium"),
    "low": (STATUS["warning"], "🟡", "Low"),
}
RISK = {
    "High": (STATUS["critical"], "🔴"),
    "Medium": (STATUS["warning"], "🟠"),
    "Low": (STATUS["good"], "🟢"),
}
BENIGN = (STATUS["good"], "🟢", "Benign")
GRID = "rgba(128,128,128,0.18)"


# ---------------------------------------------------------------- page setup
def setup_page(title: str, icon: str = "🛰️") -> None:
    st.set_page_config(page_title=f"{title} · LogSentinel", page_icon=icon, layout="wide")
    st.markdown(
        """<style>
        .block-container {padding-top: 2rem; max-width: 1400px;}
        div[data-testid="stMetricValue"] {font-variant-numeric: tabular-nums;}
        .ls-tile {border-radius: 10px; padding: 12px 14px; border: 1px solid rgba(128,128,128,.25);
                  border-left-width: 6px; margin-bottom: 10px;}
        .ls-tile h4 {margin: 0 0 4px 0; font-size: 0.95rem;}
        .ls-tile p {margin: 0; font-size: 0.82rem; opacity: .8;}
        </style>""",
        unsafe_allow_html=True,
    )


def page_header(title: str, subtitle: str) -> None:
    st.title(title)
    st.caption(subtitle)


# ---------------------------------------------------------------- data loading
def data_mode() -> str:
    return st.session_state.get("data_mode", "outputs" if (OUTPUTS / "anomalies.json").exists() else "fixtures")


def path_for(name: str, mode: str | None = None) -> Path:
    mode = mode or data_mode()
    fname = FILES[name][0]
    if mode == "fixtures":
        return FIXTURES / fname
    return (PROCESSED if fname.endswith(".parquet") else OUTPUTS) / fname


@st.cache_data(show_spinner=False)
def _read(path: str, mtime: float) -> Any:  # mtime busts the cache when the file changes
    p = Path(path)
    if p.suffix == ".parquet":
        return pd.read_parquet(p)
    if p.suffix == ".json":
        return json.loads(p.read_text(encoding="utf-8"))
    return p.read_text(encoding="utf-8")


def available(name: str) -> bool:
    return path_for(name).exists()


def load(name: str) -> Any:
    """Raw content: DataFrame (parquet), list/dict (json), str (md); None if missing or unreadable."""
    p = path_for(name)
    if not p.exists():
        return None
    try:
        return _read(str(p), p.stat().st_mtime)
    except Exception as e:  # corrupt / half-written file during integration
        st.warning(f"Could not read `{p.name}`: {e}")
        return None


TS_COLS = ("ts", "ts_start", "ts_end", "window_start", "as_of")


def load_df(name: str) -> pd.DataFrame:
    """Always a DataFrame (empty if missing); timestamp columns parsed to UTC."""
    data = load(name)
    if data is None:
        return pd.DataFrame()
    df = data.copy() if isinstance(data, pd.DataFrame) else pd.DataFrame(data if isinstance(data, list) else [data])
    for c in TS_COLS:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c], utc=True, errors="coerce")
    return df


@st.cache_data(show_spinner=False)
def incident_truth() -> list[dict]:
    p = SYNTHETIC_RAW / "incident_truth.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


@st.cache_data(show_spinner=False)
def services_catalog() -> dict[str, dict]:
    p = ROOT / "config" / "services.yaml"
    if not p.exists():
        return {}
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("services", {}) or {}


def missing_note(name: str) -> None:
    fname, owner = FILES[name]
    st.info(f"Waiting for **{fname}** (owner: {owner}). Mode: `{data_mode()}`. Switch data mode in the sidebar or run the pipeline.", icon="⏳")


# ---------------------------------------------------------------- sidebar
def known_sources() -> list[str]:
    srcs: list[str] = []
    for name in ("events", "metrics", "windows"):
        df = load(name)
        if isinstance(df, pd.DataFrame) and "source" in df.columns:
            srcs += [s for s in df["source"].dropna().unique().tolist() if s not in srcs]
    if not srcs:
        srcs = sorted({v.get("source") for v in services_catalog().values() if v.get("source")})
    order = ["synthetic", "openstack", "hdfs", "bgl"]
    return sorted(srcs, key=lambda s: order.index(s) if s in order else 99)


def sidebar() -> str:
    with st.sidebar:
        st.markdown("### 🛰️ LogSentinel")
        modes = ["outputs", "fixtures"]
        st.session_state["data_mode"] = st.radio(
            "Data", modes, index=modes.index(data_mode()), horizontal=True,
            help="outputs = real pipeline results; fixtures = mock files from tests/fixtures",
        )
        sources = known_sources() or ["synthetic"]
        cur = st.session_state.get("source")
        st.session_state["source"] = st.selectbox(
            "Log source", sources, index=sources.index(cur) if cur in sources else 0,
            help="Each source is analysed on its own timeline (different eras).",
        )
        with st.expander("Pipeline files", expanded=False):
            for name, (fname, owner) in FILES.items():
                st.markdown(f"{'✅' if available(name) else '⬜'} `{fname}` · {owner}")
    return st.session_state["source"]


# ---------------------------------------------------------------- colours, badges, blocks
def service_colors(services: list[str]) -> dict[str, str]:
    """Stable colour per service: catalogue order first (colour follows the entity, never rank)."""
    order = list(services_catalog().keys())
    ranked = sorted(set(services), key=lambda s: (order.index(s) if s in order else 10_000, s))
    # slot index is the service's position among ITS source's catalogue entries, so filtering never repaints
    colors: dict[str, str] = {}
    by_source: dict[str, list[str]] = {}
    for svc, meta in services_catalog().items():
        by_source.setdefault(meta.get("source", "?"), []).append(svc)
    for svc in ranked:
        src = services_catalog().get(svc, {}).get("source")
        peers = by_source.get(src, [])
        idx = peers.index(svc) if svc in peers else None
        if idx is None:  # unknown service: next free slot after catalogued ones
            used = {c for c in colors.values()}
            free = [c for c in SERIES if c not in used]
            colors[svc] = free[0] if free else OTHER_GRAY
        else:
            colors[svc] = SERIES[idx] if idx < len(SERIES) else OTHER_GRAY
    return colors


def severity_badge(sev: str | None) -> str:
    color, icon, label = SEVERITY.get(str(sev).lower(), (OTHER_GRAY, "⚪", str(sev)))
    return f"{icon} {label}"


def risk_badge(level: str | None) -> str:
    color, icon = RISK.get(str(level), (OTHER_GRAY, "⚪"))
    return f"{icon} {level}"


def kpi_row(items: dict[str, Any]) -> None:
    cols = st.columns(len(items))
    for col, (label, value) in zip(cols, items.items()):
        col.metric(label, "–" if value is None else (f"{value:,}" if isinstance(value, int) else value))


def tile(title: str, body: str, color: str) -> None:
    st.markdown(f'<div class="ls-tile" style="border-left-color:{color}"><h4>{title}</h4><p>{body}</p></div>',
                unsafe_allow_html=True)


def evidence_block(evidence: dict | None) -> None:
    if not isinstance(evidence, dict) or not evidence:
        st.caption("No evidence attached.")
        return
    if evidence.get("window"):
        st.markdown(f"**Window:** `{evidence['window']}`")
    logs = evidence.get("log_samples") or []
    if logs:
        st.markdown("**Log evidence**")
        st.code("\n".join(map(str, logs)), language="log")
    metrics = evidence.get("metrics") or {}
    if metrics:
        st.markdown("**Metric snapshot**")
        cols = st.columns(min(4, len(metrics)))
        for i, (k, v) in enumerate(metrics.items()):
            cols[i % len(cols)].metric(k, f"{v:,.3g}" if isinstance(v, (int, float)) else str(v))
    extra = {k: v for k, v in evidence.items() if k not in ("window", "log_samples", "metrics")}
    if extra:
        st.json(extra, expanded=False)


def style_fig(fig: go.Figure, height: int = 400) -> go.Figure:
    """Recessive grid/axes, 2px lines, unified hover; works with Streamlit light & dark themes."""
    fig.update_layout(
        height=height, margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None),
        font=dict(family='system-ui, -apple-system, "Segoe UI", sans-serif', size=12),
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, ticks="outside", tickcolor=GRID)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, rangemode="tozero")
    fig.update_traces(selector=dict(type="scatter"), line=dict(width=2))
    return fig


METRIC_COLS = ["cpu_pct", "mem_pct", "latency_p95_ms", "req_rate"]


def timeseries(src: str) -> pd.DataFrame:
    """Per-minute frame per service for one source: ts, service, log_count, error_count, metric columns.

    Prefers windows.parquet (Codex); falls back to aggregating events.parquet (A); joins metrics.parquet
    when windows don't already carry metric columns. Uses the LOG-based error count (error_count/log_count);
    request error_rate from metrics is intentionally not used here (name clash, see PROGRESS_B.md).
    """
    windows, events, metrics = load_df("windows"), load_df("events"), load_df("metrics")
    base = pd.DataFrame(columns=["ts", "service"])
    if not windows.empty and "source" in windows:
        w = windows[windows["source"] == src].rename(columns={"window_start": "ts"})
        keep = ["ts", "service"] + [c for c in ["log_count", "error_count", *METRIC_COLS] if c in w.columns]
        base = w[keep]
    elif not events.empty and "source" in events:
        e = events[events["source"] == src].copy()
        e["ts"] = e["ts"].dt.floor("1min")
        e["is_err"] = e["level"].isin(["ERROR", "FATAL"])
        g = e.groupby(["service", "ts"]).agg(log_count=("level", "size"), error_count=("is_err", "sum"))
        if "latency_ms" in e and e["latency_ms"].notna().any():
            g["log_latency_p95"] = e.groupby(["service", "ts"])["latency_ms"].quantile(0.95)
        base = g.reset_index()
    if not all(c in base.columns for c in METRIC_COLS) and not metrics.empty and "source" in metrics:
        m = metrics[metrics["source"] == src][["ts", "service", *[c for c in METRIC_COLS if c in metrics.columns]]]
        m = m.assign(ts=m["ts"].dt.floor("1min"))
        # metrics win over same-named log-derived columns (e.g. windows' log-based latency_p95_ms)
        base = base.drop(columns=[c for c in m.columns if c in base.columns and c not in ("ts", "service")])
        base = m if base.empty else base.merge(m, on=["ts", "service"], how="outer")
    if "latency_p95_ms" not in base.columns and "log_latency_p95" in base.columns:
        base = base.rename(columns={"log_latency_p95": "latency_p95_ms"})
    if base.empty:
        return base
    for c in ("log_count", "error_count"):
        if c in base:
            base[c] = base[c].fillna(0)
    return base.sort_values("ts").reset_index(drop=True)


def pick_bucket(start: pd.Timestamp, end: pd.Timestamp, max_points: int = 600) -> str:
    """Smallest resample rule that keeps a series under max_points."""
    span_min = max(1.0, (end - start).total_seconds() / 60)
    for rule, minutes in [("1min", 1), ("5min", 5), ("15min", 15), ("1h", 60), ("6h", 360), ("1D", 1440), ("7D", 10080)]:
        if span_min / minutes <= max_points:
            return rule
    return "30D"
