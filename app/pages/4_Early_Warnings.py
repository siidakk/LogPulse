"""Early Warnings: how many minutes BEFORE each known failure we raised the alarm,
and proof that a normal traffic spike was NOT treated as an incident.
(owner: Codex; first version added at Day 1 integration)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # find app/ui.py even when run on its own

import pandas as pd
import plotly.express as px
import streamlit as st

import ui

SLACK = pd.Timedelta(minutes=5)   # breadcrumbs (deploy/config logs) come just before a scenario starts

ui.setup_page("Early Warnings", "⏱️")
source = ui.sidebar()
ui.page_header("⏱️ Early Warnings",
               "How early did we warn before each known failure, and did we ignore harmless traffic spikes?")

anom = ui.load_df("anomalies")
truth = ui.incident_truth()
if anom.empty:
    ui.missing_note("anomalies")
    st.stop()
if source != "synthetic" or not truth:
    st.info("Early-warning lead times need **known failure times**. Only the **synthetic** source has them "
            "(`incident_truth.json`). Pick **synthetic** in the sidebar.")
    st.stop()

anom = anom[anom["source"] == "synthetic"]
real = anom[anom["type"] != "benign_traffic_spike"]
benign = anom[anom["type"] == "benign_traffic_spike"]


def minutes(df: pd.DataFrame) -> int:
    return int(((df["ts_end"] - df["ts_start"]).dt.total_seconds() / 60).sum())


def scenario_hits(sc: dict) -> pd.DataFrame:
    """Real anomalies on the scenario's services, from its start (minus slack) up to the failure."""
    fail = pd.to_datetime(sc["failure_ts"], utc=True)
    start = pd.to_datetime(sc.get("start_ts") or sc["failure_ts"], utc=True) - SLACK
    services = set(sc.get("affected_services") or []) | {sc["root_service"]}
    h = real[real["service"].isin(services) & real["ts_start"].between(start, fail)].copy()
    h["lead_min"] = (fail - h["ts_start"]).dt.total_seconds() / 60
    return h.sort_values("ts_start")


incidents = [sc for sc in truth if sc.get("is_incident") and sc.get("failure_ts")]
non_incidents = [sc for sc in truth if not sc.get("is_incident")]
rows = []
for sc in incidents:
    h = scenario_hits(sc)
    root = h[h["service"] == sc["root_service"]]
    rows.append({
        "Scenario": sc["scenario"], "Failure type": sc["type"], "Root service": sc["root_service"],
        "Failure at (UTC)": pd.to_datetime(sc["failure_ts"]).strftime("%H:%M"),
        "First warning (UTC)": h["ts_start"].min().strftime("%H:%M") if not h.empty else "–",
        "Warned (min before)": round(h["lead_min"].max()) if not h.empty else None,
        "Root service warned (min before)": round(root["lead_min"].max()) if not root.empty else None,
        "Warnings before failure": len(h),
        "High severity": int((h["severity"] == "high").sum()),
    })
summary = pd.DataFrame(rows)

# ------------------------------------------------------------------ KPIs
warned = summary["Warned (min before)"].notna().sum() if not summary.empty else 0
leads = summary["Root service warned (min before)"].dropna() if not summary.empty else pd.Series(dtype=float)
false_in_benign = 0
for sc in non_incidents:
    s = pd.to_datetime(sc["start_ts"], utc=True)
    e = pd.to_datetime(sc.get("end_ts") or sc["start_ts"], utc=True)
    services = set(sc.get("affected_services") or []) | {sc["root_service"]}
    false_in_benign += len(real[real["service"].isin(services) & real["ts_start"].between(s, e)])
ui.kpi_row({
    "Failures warned in advance": f"{warned} / {len(incidents)}",
    "Median warning (root service)": f"{leads.median():.0f} min" if not leads.empty else None,
    "Best warning (root service)": f"{leads.max():.0f} min" if not leads.empty else None,
    "Benign spike minutes recognised": minutes(benign),
    "False alarms in benign spike": false_in_benign,
})

st.subheader("Lead time per failure")
st.dataframe(summary, hide_index=True, width="stretch")

# ------------------------------------------------------------------ per-scenario timelines
SEV_COLORS = {"high": ui.STATUS["critical"], "med": ui.STATUS["serious"], "low": ui.STATUS["warning"]}
for sc in incidents:
    h = scenario_hits(sc)
    fail = pd.to_datetime(sc["failure_ts"], utc=True)
    with st.expander(f"**{sc['scenario']} · {sc['type']}**: root **{sc['root_service']}**, "
                     f"failure at {fail:%H:%M} UTC", expanded=sc is incidents[0]):
        st.caption(sc.get("description", ""))
        if h.empty:
            st.warning("No warning was raised before this failure.")
            continue
        first = h.iloc[0]
        st.markdown(f"First warning: **{first['type']}** on **{first['service']}** at "
                    f"**{first['ts_start']:%H:%M} UTC**, **{first['lead_min']:.0f} minutes** before the failure.")
        fig = px.scatter(h, x="ts_start", y="service", color="severity", symbol="type",
                         color_discrete_map=SEV_COLORS,
                         hover_data={"type": True, "detector": True, "lead_min": ":.0f", "id": True})
        fig.update_traces(marker_size=12)
        fig.add_vline(x=fail, line_dash="dash", line_color=ui.STATUS["critical"])
        fig.add_annotation(x=fail, y=1, yref="paper", text="failure", showarrow=False,
                           font_color=ui.STATUS["critical"], yanchor="bottom")
        ui.style_fig(fig, 320)
        st.plotly_chart(fig, width="stretch")
        per_service = (h.groupby("service")
                         .agg(first_warning=("ts_start", "min"), minutes_before=("lead_min", "max"),
                              warnings=("id", "size"), types=("type", lambda x: ", ".join(sorted(set(x)))))
                         .sort_values("first_warning").reset_index())
        per_service["first_warning"] = per_service["first_warning"].dt.strftime("%H:%M")
        per_service["minutes_before"] = per_service["minutes_before"].round().astype(int)
        st.dataframe(per_service, hide_index=True, width="stretch")

# ------------------------------------------------------------------ benign spike
st.subheader("Normal spike, correctly ignored")
for sc in non_incidents:
    s = pd.to_datetime(sc["start_ts"], utc=True)
    e = pd.to_datetime(sc.get("end_ts") or sc["start_ts"], utc=True)
    b = benign[benign["ts_start"].between(s - SLACK, e + SLACK)]
    services = set(sc.get("affected_services") or []) | {sc["root_service"]}
    leaked = real[real["service"].isin(services) & real["ts_start"].between(s, e)]
    color = ui.STATUS["good"] if leaked.empty else ui.STATUS["serious"]
    body = (f"{s:%H:%M}–{e:%H:%M} UTC · traffic went up but errors and latency stayed normal. "
            f"Marked benign on {b['service'].nunique()} service(s), {minutes(b)} service-minutes in total. "
            + ("No alarms raised. ✅" if leaked.empty else f"{len(leaked)} alarm(s) still raised. ⚠️"))
    ui.tile(f"🟢 {sc['scenario']} · {sc['type']} (not an incident)", body, color)
    if not b.empty:
        ev = pd.json_normalize(b["evidence"].tolist()) if "evidence" in b else pd.DataFrame()
        if not ev.empty:
            cols = {"metrics.load_ratio": "load ×normal", "metrics.error_rate": "error rate",
                    "metrics.latency_p95_ms": "latency p95 (ms)", "metrics.latency_baseline_ms": "normal latency (ms)",
                    "metrics.cpu_pct": "CPU %"}
            show = ev[[c for c in cols if c in ev]].rename(columns=cols)
            show.insert(0, "minute", b["ts_start"].dt.strftime("%H:%M").values)
            show.insert(1, "service", b["service"].values)
            with st.expander("Why we called it normal (per minute)"):
                st.dataframe(show, hide_index=True, width="stretch")
