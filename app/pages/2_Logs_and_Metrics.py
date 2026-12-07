"""Logs & Metrics: per-service time series with anomaly windows overlaid (owner: Claude Pro B)."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import ui

ui.setup_page("Logs & Metrics", "📈")
source = ui.sidebar()
ui.page_header("📈 Logs & Metrics", f"Source **{source}**: log volume, error rate and resource metrics per service. Shaded bands are detected anomaly windows.")

# ------------------------------------------------------------------ assemble a per-minute frame
PANELS = {  # key -> (title, unit-suffix)
    "log_count": ("Log volume", "lines"),
    "error_rate_pct": ("Log error rate", "% of lines ERROR/FATAL"),
    "req_rate": ("Request rate", "req/min"),
    "cpu_pct": ("CPU", "%"),
    "mem_pct": ("Memory", "%"),
    "latency_p95_ms": ("Latency p95", "ms"),
}
df = ui.timeseries(source)
if df.empty:
    ui.missing_note("events")
    st.stop()

services_all = sorted(df["service"].dropna().unique().tolist())
colors = ui.service_colors(services_all)
avail_panels = [k for k in PANELS if (k == "error_rate_pct" and "error_count" in df) or k in df.columns]

# ------------------------------------------------------------------ filter row
t_min, t_max = df["ts"].min().to_pydatetime(), df["ts"].max().to_pydatetime()
c1, c2, c3 = st.columns([2, 2, 3])
services = c1.multiselect("Services", services_all, default=services_all)
panels = c2.multiselect("Panels", avail_panels, default=avail_panels,
                        format_func=lambda k: PANELS[k][0])
if t_max > t_min:
    rng = c3.slider("Time range (UTC)", min_value=t_min, max_value=t_max, value=(t_min, t_max),
                    step=timedelta(minutes=1) if (t_max - t_min) < timedelta(days=3) else timedelta(hours=1),
                    format="MM-DD HH:mm")
else:
    rng = (t_min, t_max)
c4, c5, _ = st.columns([2, 2, 3])
show_truth = c4.toggle("Show ground-truth failures", value=False, disabled=source != "synthetic",
                       help="Validation only: marks the scripted failure times from incident_truth.json")
show_benign = c5.toggle("Show benign spikes", value=True)

if not services or not panels:
    st.warning("Pick at least one service and one panel.")
    st.stop()

lo, hi = pd.Timestamp(rng[0]), pd.Timestamp(rng[1])
lo = lo.tz_localize("UTC") if lo.tzinfo is None else lo
hi = hi.tz_localize("UTC") if hi.tzinfo is None else hi
view = df[df["service"].isin(services) & df["ts"].between(lo, hi)]
bucket = ui.pick_bucket(lo, hi)

# resample per service to the bucket
agg = {c: "sum" for c in ["log_count", "error_count"] if c in view}
agg.update({c: "mean" for c in ["cpu_pct", "mem_pct", "req_rate"] if c in view})
if "latency_p95_ms" in view:
    agg["latency_p95_ms"] = "max"
res = pd.concat(
    [g.set_index("ts")[list(agg)].resample(bucket).agg(agg).reset_index().assign(service=svc)
     for svc, g in view.groupby("service")],
    ignore_index=True,
) if not view.empty else pd.DataFrame(columns=["ts", "service", *agg])
if "error_count" in res and "log_count" in res:
    res["error_rate_pct"] = (res["error_count"] / res["log_count"].where(res["log_count"] > 0) * 100).fillna(0)

st.caption(f"{len(services)} service(s) · bucket **{bucket}** · {lo:%Y-%m-%d %H:%M} → {hi:%Y-%m-%d %H:%M} UTC")

# ------------------------------------------------------------------ chart: small multiples, shared x
fig = make_subplots(rows=len(panels), cols=1, shared_xaxes=True, vertical_spacing=0.035,
                    subplot_titles=[f"{PANELS[p][0]} ({PANELS[p][1]})" for p in panels])
for r, p in enumerate(panels, start=1):
    for svc in services:
        s = res[res["service"] == svc]
        if s.empty or p not in s:
            continue
        fig.add_trace(go.Scatter(
            x=s["ts"], y=s[p], mode="lines", name=svc, legendgroup=svc, showlegend=(r == 1),
            line=dict(color=colors[svc], width=2),
            hovertemplate=f"{svc}: %{{y:,.2f}}<extra></extra>",
        ), row=r, col=1)

# anomaly bands + hoverable markers on the first panel
anom = ui.load_df("anomalies")
n_bands = 0
if not anom.empty and {"source", "service", "ts_start"}.issubset(anom.columns):
    a = anom[(anom["source"] == source) & anom["service"].isin(services)].copy()
    a["ts_end"] = a["ts_end"].fillna(a["ts_start"]) if "ts_end" in a else a["ts_start"]
    a = a[(a["ts_end"] >= lo) & (a["ts_start"] <= hi)]
    if not show_benign and "type" in a:
        a = a[a["type"] != "benign_traffic_spike"]
    sev_rank = {"high": 0, "med": 1, "low": 2}
    a = a.assign(_r=a.get("severity", pd.Series("low", index=a.index)).map(sev_rank).fillna(3)).sort_values("_r").head(150)
    min_w = pd.Timedelta(bucket)
    # Build all band shapes at once: fig.add_vrect(row="all") is O(n²) and froze the page at ~250 anomalies.
    shapes = []
    for _, row in a.iterrows():
        benign = row.get("type") == "benign_traffic_spike"
        color = ui.BENIGN[0] if benign else ui.SEVERITY.get(str(row.get("severity")), (ui.OTHER_GRAY,))[0]
        x1 = max(row["ts_end"], row["ts_start"] + min_w)
        for r in range(1, len(panels) + 1):
            sfx = "" if r == 1 else str(r)
            shapes.append(dict(type="rect", xref=f"x{sfx}", yref=f"y{sfx} domain", x0=row["ts_start"], x1=x1,
                               y0=0, y1=1, fillcolor=color, opacity=0.13, line_width=0, layer="below"))
        n_bands += 1
    fig.update_layout(shapes=shapes)
    if not a.empty:
        top_panel = panels[0]
        ymax = res[top_panel].max() if top_panel in res and res[top_panel].notna().any() else 1
        labels = a.apply(lambda r: f"{'Benign' if r.get('type') == 'benign_traffic_spike' else ui.SEVERITY.get(str(r.get('severity')), ('', '', r.get('severity')))[2]}"
                                   f" · {r.get('type')} · {r['service']}", axis=1)
        fig.add_trace(go.Scatter(
            x=a["ts_start"], y=[ymax * 1.05] * len(a), mode="markers", name="anomaly", showlegend=False,
            marker=dict(symbol="triangle-down", size=10,
                        color=[ui.BENIGN[0] if t == "benign_traffic_spike" else ui.SEVERITY.get(str(s), (ui.OTHER_GRAY,))[0]
                               for t, s in zip(a.get("type", [None] * len(a)), a.get("severity", [None] * len(a)))],
                        line=dict(width=1.5, color="white")),
            text=labels, hovertemplate="%{text}<extra></extra>",
        ), row=1, col=1)

if show_truth and source == "synthetic":
    for d in ui.incident_truth():
        if d.get("failure_ts"):
            ft = pd.Timestamp(d["failure_ts"])
            if lo <= ft <= hi:
                fig.add_vline(x=ft, line=dict(color=ui.STATUS["critical"], dash="dash", width=1.5), row="all", col=1)
                fig.add_annotation(x=ft, y=1.0, yref="paper", text=f"{d['scenario']} failure", showarrow=False,
                                   yanchor="bottom", font=dict(size=11))

ui.style_fig(fig, height=max(320, 190 * len(panels)))
st.plotly_chart(fig, width="stretch", theme="streamlit")

legend_bits = [f"{ui.SEVERITY[k][1]} {ui.SEVERITY[k][2]} severity" for k in ("high", "med", "low")] + [f"{ui.BENIGN[1]} benign traffic spike"]
st.caption(f"Shaded bands ({n_bands} shown): " + " · ".join(legend_bits)
           + ("" if not anom.empty else " · no anomalies.json yet"))

# ------------------------------------------------------------------ table view + raw log lines
with st.expander("Data table (resampled)"):
    st.dataframe(res, width="stretch", hide_index=True)

with st.expander("Log lines in this range", expanded=False):
    events = ui.load_df("events")
    if events.empty:
        ui.missing_note("events")
    else:
        e = events[(events["source"] == source) & events["service"].isin(services) & events["ts"].between(lo, hi)]
        f1, f2 = st.columns([1, 3])
        levels = f1.multiselect("Levels", ["FATAL", "ERROR", "WARN", "INFO", "DEBUG"], default=["FATAL", "ERROR", "WARN"])
        kw = f2.text_input("Keyword (case-insensitive)", "")
        e = e[e["level"].isin(levels)]
        if kw:
            e = e[e["message"].str.contains(kw, case=False, na=False, regex=False)]
        st.caption(f"{len(e):,} matching lines (showing up to 300)")
        cols = [c for c in ["ts", "service", "host", "level", "message", "entity_id", "event_id"] if c in e.columns]
        st.dataframe(e[cols].head(300), width="stretch", hide_index=True)
