"""Data Explorer page (owner: A). Proves "Understand the Logs".

Run:  streamlit run app/Home.py   (or directly: streamlit run app/pages/1_Data_Explorer.py)
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from agents import ingest  # noqa: E402
from reports import eda    # noqa: E402

EVENTS = ROOT / "data" / "processed" / "events.parquet"
WINDOWS = ROOT / "data" / "processed" / "windows.parquet"
REPORT = ROOT / "outputs" / "day1_report.md"
RAW_FILES = {"hdfs": "loghub/hdfs/*.log", "bgl": "loghub/bgl/*.log",
             "openstack": "loghub/openstack/*.log", "synthetic": "synthetic/*.jsonl"}
LEVEL_COLORS = {"DEBUG": "#9aa0a6", "INFO": "#4c8bf5", "WARN": "#f4b400",
                "ERROR": "#e8710a", "FATAL": "#d93025"}

st.set_page_config(page_title="Data Explorer · LogSentinel", layout="wide")
st.title("1 · Data Explorer")
st.caption("How we turn raw, messy logs from 4 different systems into one clean, structured table.")


@st.cache_data
def load() -> tuple[pd.DataFrame, pd.DataFrame | None]:
    ev = pd.read_parquet(EVENTS)
    w = pd.read_parquet(WINDOWS) if WINDOWS.exists() else None
    return ev, w


if not EVENTS.exists():
    st.warning("No parsed data yet. Run `python -m agents.ingest` (or `python pipeline.py --day1`).")
    st.stop()

events, windows = load()
sources = sorted(events["source"].unique())
source = st.selectbox("Log source", sources)
ev = events[events["source"] == source]

# --- Summary cards ---------------------------------------------------------
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Log lines", f"{len(ev):,}")
c2.metric("Services", ev["service"].nunique())
c3.metric("Message types (templates)", ev["event_id"].nunique())
c4.metric("ERROR / FATAL", f"{100 * ev['level'].isin(['ERROR', 'FATAL']).mean():.1f}%")
c5.metric("Time range", f"{ev['ts'].min():%Y-%m-%d}", f"to {ev['ts'].max():%Y-%m-%d %H:%M}", delta_color="off")

if ev["label"].notna().any():
    st.info(f"This source has labels: **{int((ev['label'] == 1).sum())}** lines are marked as alerts. "
            "We use them to measure precision and recall.")

# --- Level mix + volume over time -----------------------------------------
left, right = st.columns(2)
with left:
    st.subheader("Level mix")
    lm = eda.level_mix(events, source)
    st.plotly_chart(px.bar(lm, x="level", y="count", color="level", color_discrete_map=LEVEL_COLORS),
                    width="stretch")
with right:
    st.subheader("Log volume over time")
    freq = "1D" if (ev["ts"].max() - ev["ts"].min()) > pd.Timedelta(days=3) else "5min"
    vol = (ev.set_index("ts").groupby("level").resample(freq).size()
             .rename("lines").reset_index())
    st.plotly_chart(px.bar(vol, x="ts", y="lines", color="level", color_discrete_map=LEVEL_COLORS),
                    width="stretch")

# --- Templates -------------------------------------------------------------
st.subheader("Top message types (templates)")
st.caption(f"Template mining collapsed {len(ev):,} lines into {ev['event_id'].nunique()} message types. "
           "Changing parts (ids, numbers, IPs) become placeholders like <NUM> or <*>.")
t1, t2 = st.tabs(["All levels", "WARN / ERROR / FATAL only"])
t1.dataframe(eda.top_templates(events, source), width="stretch", hide_index=True)
t2.dataframe(eda.top_templates(events, source, errors_only=True), width="stretch", hide_index=True)

# --- Raw vs parsed ---------------------------------------------------------
st.subheader("Raw line → parsed row")
st.caption("The ingestion agent cuts each raw line into the same columns, whatever system it came from.")
raw_paths = sorted((ROOT / "data" / "raw").glob(RAW_FILES[source]))
if raw_paths and source != "synthetic":
    lines = ingest.read_lines(raw_paths[0])
    n = st.slider("Line number", 1, len(lines), 1)
    line = lines[n - 1]
    parser = ingest.PARSERS[source][1]
    parsed = parser(line) or {}
    if parsed:
        parsed["error_code"] = ingest.extract_error_code(parsed["message"])
        parsed["template"] = ingest.mask(parsed["message"])
    a, b = st.columns(2)
    a.markdown("**Raw**")
    a.code(line, language=None, wrap_lines=True)
    b.markdown("**Parsed**")
    b.json({k: (str(v) if v is not None else None) for k, v in parsed.items()})
else:
    st.dataframe(ev.head(10), width="stretch", hide_index=True)

# --- Risky keywords + baselines -------------------------------------------
left, right = st.columns([1, 2])
with left:
    st.subheader("Risky keywords")
    kw = eda.risky_keyword_counts(events)
    kw = kw[kw["source"] == source]
    if kw.empty:
        st.write("None found.")
    else:
        st.dataframe(kw[["keyword", "count"]], hide_index=True, width="stretch")
with right:
    st.subheader("Baselines: what 'normal' looks like per service")
    st.caption("Median = a typical active minute. p95 = a busy-but-still-normal minute. "
               "CPU, memory and request rate appear for sources that have metrics (synthetic). The detectors compare every minute against these.")
    if windows is not None:
        b = eda.service_baselines(windows)
        st.dataframe(b[b["source"] == source].drop(columns="source").dropna(axis=1, how="all"), hide_index=True, width="stretch")
    else:
        st.write("Run the feature builder to compute baselines.")

with st.expander("Parsed sample (first 50 rows)"):
    st.dataframe(ev.head(50), width="stretch", hide_index=True)

# --- Day 1 report download --------------------------------------------------
st.divider()
if REPORT.exists():
    st.download_button("Download Day 1 report", REPORT.read_bytes(), file_name="day1_report.md",
                       mime="text/markdown")
else:
    st.caption("Day 1 report not generated yet: run `python -m reports.day1_report`.")
