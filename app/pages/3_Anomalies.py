"""Anomalies: filterable list with evidence, plus benign-vs-real spike comparison (owner: Claude Pro B)."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import ui

ui.setup_page("Anomalies", "🚨")
source = ui.sidebar()
ui.page_header("🚨 Anomalies", f"Source **{source}**: everything the Log Analysis Agent flagged, with the evidence behind it.")

anom = ui.load_df("anomalies")
if anom.empty:
    ui.missing_note("anomalies")
    st.stop()

anom = anom[anom["source"] == source] if "source" in anom else anom
if anom.empty:
    st.info(f"No anomalies for source **{source}**.")
    st.stop()
for col, default in [("type", "unknown"), ("severity", "low"), ("detector", "?"), ("score", float("nan"))]:
    if col not in anom:
        anom[col] = default
if "ts_end" not in anom:
    anom["ts_end"] = anom["ts_start"]

is_benign = anom["type"] == "benign_traffic_spike"
real, benign = anom[~is_benign], anom[is_benign]

# ------------------------------------------------------------------ KPIs
lead = real["lead_time_min"].dropna() if "lead_time_min" in real else pd.Series(dtype=float)
ui.kpi_row({
    "Anomalies": len(real),
    "High severity": int((real["severity"] == "high").sum()),
    "Services affected": int(real["service"].nunique()),
    "Benign spikes explained": len(benign),
    "Best early warning": f"{lead.max():.0f} min" if not lead.empty else None,
})

# ------------------------------------------------------------------ filters (one row)
f1, f2, f3, f4 = st.columns(4)
svc_sel = f1.multiselect("Service", sorted(real["service"].unique()))
type_sel = f2.multiselect("Type", sorted(real["type"].unique()))
sev_sel = f3.multiselect("Severity", ["high", "med", "low"], format_func=ui.severity_badge)
det_sel = f4.multiselect("Detector", sorted(real["detector"].astype(str).unique()))
view = real
for col, sel in [("service", svc_sel), ("type", type_sel), ("severity", sev_sel), ("detector", det_sel)]:
    if sel:
        view = view[view[col].astype(str).isin(sel)]

# ------------------------------------------------------------------ charts
SEV_ORDER = ["high", "med", "low"]
c1, c2 = st.columns(2)
with c1:
    st.markdown("**Top affected services**")
    counts = view.groupby(["service", "severity"]).size().unstack(fill_value=0).reindex(columns=SEV_ORDER, fill_value=0)
    counts = counts.loc[counts.sum(axis=1).sort_values().index]
    fig = go.Figure()
    for sev in SEV_ORDER:
        color, icon, label = ui.SEVERITY[sev]
        fig.add_trace(go.Bar(y=counts.index, x=counts[sev], orientation="h", name=f"{label}",
                             marker=dict(color=color, line=dict(width=2, color="rgba(0,0,0,0)")),
                             hovertemplate=f"%{{y}} · {label}: %{{x}}<extra></extra>"))
    fig.update_layout(barmode="stack", bargap=0.35)
    ui.style_fig(fig, height=max(220, 46 * len(counts) + 80)).update_layout(hovermode="closest")
    st.plotly_chart(fig, width="stretch", theme="streamlit")
with c2:
    st.markdown("**Anomalies by type**")
    by_type = view["type"].value_counts().sort_values()
    fig = go.Figure(go.Bar(y=by_type.index, x=by_type.values, orientation="h", marker_color=ui.SERIES[0],
                           hovertemplate="%{y}: %{x}<extra></extra>", text=by_type.values, textposition="outside"))
    fig.update_layout(bargap=0.35, showlegend=False)
    ui.style_fig(fig, height=max(220, 46 * len(by_type) + 80)).update_layout(hovermode="closest")
    st.plotly_chart(fig, width="stretch", theme="streamlit")

# ------------------------------------------------------------------ table + evidence detail
st.subheader(f"Detected anomalies ({len(view)})")
sev_rank = {"high": 0, "med": 1, "low": 2}
table = view.assign(_r=view["severity"].map(sev_rank).fillna(3)).sort_values(["_r", "ts_start"]).reset_index(drop=True)
show = pd.DataFrame({
    "id": table["id"] if "id" in table else table.index.astype(str),
    "severity": table["severity"].map(ui.severity_badge),
    "service": table["service"],
    "type": table["type"],
    "detector": table["detector"],
    "score": pd.to_numeric(table["score"], errors="coerce").round(2),
    "start (UTC)": table["ts_start"].dt.strftime("%Y-%m-%d %H:%M"),
    "end (UTC)": table["ts_end"].dt.strftime("%H:%M"),
})
if "lead_time_min" in table:
    show["lead time (min)"] = table["lead_time_min"]
event = st.dataframe(show, width="stretch", hide_index=True, on_select="rerun",
                     selection_mode="single-row", height=min(420, 38 + 35 * len(show)))
rows = event.selection.rows if event and hasattr(event, "selection") else []
if rows:
    sel = table.iloc[rows[0]]
    st.markdown(f"#### {ui.severity_badge(sel['severity'])} · `{sel['type']}` on **{sel['service']}**")
    st.caption(f"{sel['ts_start']:%Y-%m-%d %H:%M} → {sel['ts_end']:%H:%M} UTC · detector `{sel['detector']}` · score {sel['score']}")
    ui.evidence_block(sel.get("evidence"))
else:
    st.caption("Select a row to see its evidence (log lines, metric snapshot, window).")

# ------------------------------------------------------------------ benign vs real
st.divider()
st.subheader("🟢 Explained: not an incident")
st.caption("Traffic spikes where volume rose but error rate and latency stayed normal. The agent classifies these as benign instead of alerting.")
if benign.empty:
    st.info("No benign traffic spikes were classified for this source.")
else:
    for _, b in benign.sort_values("ts_start").iterrows():
        ui.tile(f"🟢 Benign traffic spike · {b['service']}",
                f"{b['ts_start']:%Y-%m-%d %H:%M} → {b['ts_end']:%H:%M} UTC · detector {b['detector']}", ui.BENIGN[0])

    ts_df = ui.timeseries(source)
    spikes = real[real["type"].isin(["error_spike", "latency_spike", "volume_spike", "cpu_high"])]
    if not ts_df.empty and not spikes.empty:
        b = benign.sort_values("ts_start").iloc[0]
        r = spikes.assign(_r=spikes["severity"].map(sev_rank).fillna(3)).sort_values(["_r", "ts_start"]).iloc[0]
        rows_spec = [(k, t) for k, t in [("req_rate", "Request rate (req/min)"), ("log_count", "Log volume (lines/min)"),
                                         ("error_count", "Error lines / min"), ("latency_p95_ms", "Latency p95 (ms)")]
                     if k in ts_df.columns]
        if "req_rate" in dict(rows_spec) and "log_count" in dict(rows_spec):
            rows_spec = [x for x in rows_spec if x[0] != "log_count"]
        fig = make_subplots(rows=len(rows_spec), cols=2, shared_xaxes=False, shared_yaxes=True,
                            vertical_spacing=0.07, horizontal_spacing=0.04,
                            column_titles=[f"🟢 Benign: {b['service']} {b['ts_start']:%H:%M}",
                                           f"{ui.severity_badge(r['severity'])}: {r['type']} on {r['service']} {r['ts_start']:%H:%M}"],
                            row_titles=[t for _, t in rows_spec])
        for col, ev in enumerate([b, r], start=1):
            pad = pd.Timedelta(minutes=30)
            s = ts_df[(ts_df["service"] == ev["service"]) & ts_df["ts"].between(ev["ts_start"] - pad, ev["ts_end"] + pad)]
            color = ui.service_colors([ev["service"]])[ev["service"]]
            for i, (k, _) in enumerate(rows_spec, start=1):
                fig.add_trace(go.Scatter(x=s["ts"], y=s[k], mode="lines", line=dict(color=color, width=2),
                                         name=ev["service"], showlegend=False,
                                         hovertemplate=f"{ev['service']}: %{{y:,.1f}}<extra></extra>"), row=i, col=col)
                fig.add_vrect(x0=ev["ts_start"], x1=max(ev["ts_end"], ev["ts_start"] + pd.Timedelta(minutes=1)),
                              fillcolor=ui.BENIGN[0] if col == 1 else ui.SEVERITY.get(r["severity"], (ui.OTHER_GRAY,))[0],
                              opacity=0.12, line_width=0, layer="below", row=i, col=col)
        ui.style_fig(fig, height=170 * len(rows_spec) + 60)
        fig.update_annotations(font_size=12)
        st.plotly_chart(fig, width="stretch", theme="streamlit")
        st.caption("Each row uses one y-scale for both columns. Left: volume rises, errors and latency stay flat → benign. "
                   "Right: errors and latency break out → real anomaly.")
