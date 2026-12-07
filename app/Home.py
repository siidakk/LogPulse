"""LogSentinel dashboard home (owner: Claude Pro B).  Run from repo root:  streamlit run app/Home.py"""
from __future__ import annotations

import pandas as pd
import streamlit as st

import ui

ui.setup_page("Home", "🛰️")
source = ui.sidebar()

st.title("🛰️ LogSentinel")
st.markdown("##### Understand the Logs. Predict the Failure. Prevent the Incident.")
st.caption("Five collaborating agents (Ingest → Detect → Correlate → Predict → Recommend), plus an Advisor you can question in plain English.")

events, anomalies = ui.load_df("events"), ui.load_df("anomalies")
incidents, predictions = ui.load_df("incidents"), ui.load_df("predictions")
metrics = ui.load_df("metrics")

real_anoms = anomalies[anomalies.get("type", pd.Series(dtype=str)) != "benign_traffic_spike"] if not anomalies.empty else anomalies
all_services = set()
for df in (events, metrics):
    if not df.empty and "service" in df:
        all_services |= set(df["service"].dropna().unique())

ui.kpi_row({
    "Sources": len(ui.known_sources()) if (not events.empty or not metrics.empty) else None,
    "Log lines": len(events) if not events.empty else None,
    "Services": len(all_services) or None,
    "Anomalies": len(real_anoms) if not anomalies.empty else None,
    "Incidents": len(incidents) if not incidents.empty else None,
    "High-risk services": int((predictions["risk_level"] == "High").sum()) if not predictions.empty and "risk_level" in predictions else None,
})

# ------------------------------------------------------------------ service health grid
st.subheader(f"Service health · {source}")
src_services = sorted({s for df in (events, metrics) if not df.empty and "source" in df
                       for s in df.loc[df["source"] == source, "service"].dropna().unique()})
if not src_services:
    src_services = [s for s, m in ui.services_catalog().items() if m.get("source") == source]

pred_src = predictions[predictions["source"] == source] if not predictions.empty and "source" in predictions else pd.DataFrame()
anom_src = real_anoms[real_anoms["source"] == source] if not real_anoms.empty and "source" in real_anoms else pd.DataFrame()
catalog = ui.services_catalog()

if not src_services:
    st.info("No services known for this source yet.")
else:
    cols = st.columns(min(5, len(src_services)))
    for i, svc in enumerate(src_services):
        meta = catalog.get(svc, {})
        sub = f"{meta.get('tier', '')} · v{meta.get('version', '?')} · team {meta.get('team', '?')}" if meta else "uncatalogued"
        with cols[i % len(cols)]:
            p = pred_src[pred_src["service"] == svc] if not pred_src.empty else pd.DataFrame()
            if not p.empty:  # Day 2: predictions drive the tile
                row = p.sort_values("as_of").iloc[-1] if "as_of" in p else p.iloc[-1]
                color, icon = ui.RISK.get(str(row["risk_level"]), (ui.OTHER_GRAY, "⚪"))
                eta = f" · ETA ~{row['eta_minutes']:.0f} min" if pd.notna(row.get("eta_minutes")) else ""
                ui.tile(f"{icon} {svc}", f"Risk {row['risk_level']} ({row['risk_score']:.2f}){eta}<br>{sub}", color)
            else:  # Day 1: worst anomaly severity drives the tile
                a = anom_src[anom_src["service"] == svc] if not anom_src.empty else pd.DataFrame()
                if a.empty:
                    ui.tile(f"🟢 {svc}", f"No anomalies<br>{sub}", ui.STATUS["good"])
                else:
                    worst = next((s for s in ("high", "med", "low") if (a["severity"] == s).any()), "low")
                    color, icon, label = ui.SEVERITY[worst]
                    ui.tile(f"{icon} {svc}", f"{len(a)} anomalies · worst {label}<br>{sub}", color)
    st.caption("Tiles show predicted risk when predictions exist (Day 2); until then, the worst detected anomaly severity.")

# ------------------------------------------------------------------ pipeline control + status
st.subheader("Pipeline")
c1, c2 = st.columns([1, 3])
with c1:
    if st.button("▶ Run pipeline", type="primary", width="stretch"):
        try:
            import pipeline  # Codex: pipeline.run()
        except Exception as e:
            st.error(f"`pipeline.py` not available yet ({e.__class__.__name__}).")
        else:
            with st.spinner("Running agents…"):
                try:
                    pipeline.run()
                    st.cache_data.clear()
                    st.success("Pipeline finished. Outputs reloaded.")
                except Exception as e:
                    st.exception(e)
with c2:
    status = pd.DataFrame([
        {"file": fname, "owner": owner, "ready": "✅" if ui.available(name) else "⬜"}
        for name, (fname, owner) in ui.FILES.items()
    ])
    st.dataframe(status, hide_index=True, width="stretch")

st.markdown("**Pages:** Data Explorer (A) · Logs & Metrics (B) · Anomalies (B) · Early Warnings (Codex) · "
            "Incidents (A) · Predictions (Codex) · Actions (B) · Ask the Advisor (B)")
