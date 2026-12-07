"""Early Warnings: how many minutes BEFORE each known failure we raised the alarm,
and proof that a normal traffic spike was NOT treated as an incident.
(owner: Codex; first version added at Day 1 integration)
B added: real labelled logs (BGL) are graded against their own alert labels.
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

# ------------------------------------------------------------------ labelled real logs (e.g. BGL)
# Added by B: real datasets that label each line (BGL: "-" = normal, anything else = alert) give us
# real failure times too. The detectors never read `label`; it is used here only to grade them.
LOOKBACK = pd.Timedelta(minutes=60)    # how far before an alert a warning still counts
GRACE = pd.Timedelta(minutes=5)        # an alarm within 5 min after onset = caught at onset
EPISODE_GAP = pd.Timedelta(minutes=30)  # alert lines closer than this = one episode
NEARBY = pd.Timedelta(minutes=30)      # alarms this close after an episode still belong to it


def label_episodes(ev: pd.DataFrame) -> pd.DataFrame:
    """Group labelled alert lines into episodes per service: onset, end, size, first message type."""
    alerts = ev[ev["label"] == 1].sort_values("ts")
    if alerts.empty:
        return pd.DataFrame()
    alerts = alerts.assign(ep=alerts.groupby("service")["ts"].transform(lambda t: t.diff().gt(EPISODE_GAP).cumsum()))
    eps = (alerts.groupby(["service", "ep"])
                 .agg(onset=("ts", "min"), end=("ts", "max"), alert_lines=("ts", "size"),
                      hosts=("host", "nunique"), message=("template", "first"))
                 .reset_index().drop(columns="ep").sort_values("onset").reset_index(drop=True))
    eps["prev_end"] = eps.groupby("service")["end"].shift()
    return eps


def grade(eps: pd.DataFrame, alarms: pd.DataFrame) -> pd.DataFrame:
    """For each episode: first alarm on that service from LOOKBACK before onset up to onset + GRACE.
    The look-back never reaches into the previous episode on the same service."""
    out = []
    for e in eps.itertuples():
        start = max(e.onset - LOOKBACK, e.prev_end) if pd.notna(e.prev_end) else e.onset - LOOKBACK
        h = alarms[(alarms["service"] == e.service) & (alarms["ts_start"] > start)
                   & (alarms["ts_start"] <= e.onset + GRACE)]
        lead = (e.onset.floor("min") - h["ts_start"].min()).total_seconds() / 60 if not h.empty else None
        result = ("Missed" if lead is None else "Early warning" if lead >= 1 else "Caught at onset")
        out.append({"Onset (UTC)": e.onset, "Service": e.service, "Alert lines": e.alert_lines,
                    "Nodes": e.hosts, "Message type": e.message, "Result": result,
                    "Warned (min before)": round(max(lead, 0)) if lead is not None else None,
                    "Alarms raised": len(h),
                    "First alarm": f"{h.iloc[0]['type']} ({h.iloc[0]['detector']})" if not h.empty else "–"})
    return pd.DataFrame(out)


def unmatched_alarms(eps: pd.DataFrame, alarms: pd.DataFrame) -> pd.DataFrame:
    """Alarms with no labelled alert episode nearby on the same service (a precision proxy)."""
    keep = pd.Series(True, index=alarms.index)
    for e in eps.itertuples():
        near = ((alarms["service"] == e.service) & (alarms["ts_start"] > e.onset - LOOKBACK)
                & (alarms["ts_start"] <= e.end + NEARBY))
        keep &= ~near
    return alarms[keep]


def labelled_view(src: str) -> None:
    ev = ui.load_df("events")
    ev = ev[ev["source"] == src] if not ev.empty else ev
    if ev.empty or "label" not in ev or ev["label"].fillna(0).eq(0).all():
        st.info(f"**{src}** has no failure labels: the Loghub 2k samples for HDFS and OpenStack ship without "
                "them, so lead time can't be measured honestly. Pick **bgl** (alert lines are labelled in the "
                "raw log) or **synthetic** (scripted failures with exact times) in the sidebar.")
        return
    alarms = anom[(anom["source"] == src) & (anom["type"] != "benign_traffic_spike")].copy()
    eps = label_episodes(ev)
    res = grade(eps, alarms)
    caught = res["Result"].ne("Missed")
    early = res[res["Result"] == "Early warning"]
    stray = unmatched_alarms(eps, alarms)
    st.caption(f"Ground truth: **{int((ev['label'] == 1).sum())} alert lines** labelled in the raw {src.upper()} log, "
               f"grouped into **{len(eps)} alert episodes** (lines on the same service less than 30 min apart). "
               "The detectors never see these labels; they are used only to grade the alarms.")
    ui.kpi_row({
        "Alert episodes caught": f"{int(caught.sum())} / {len(res)}",
        "Warned ≥ 1 min early": len(early),
        "Best early warning": f"{early['Warned (min before)'].max():.0f} min" if not early.empty else "–",
        "Alarms with no alert nearby": f"{len(stray)} / {len(alarms)}",
    })

    st.subheader("Alarms vs labelled alerts over time")
    fig = px.scatter(alarms, x="ts_start", y="service", color="severity",
                     color_discrete_map=SEV_COLORS, opacity=0.75,
                     hover_data={"type": True, "detector": True, "id": True},
                     labels={"ts_start": "", "service": ""})
    fig.update_traces(marker_size=9)
    fig.add_scatter(x=eps["onset"], y=eps["service"], mode="markers", name="labelled alert",
                    marker=dict(symbol="x-thin", size=16, line=dict(width=3, color="#111111")),
                    customdata=eps[["alert_lines", "message"]],
                    hovertemplate="Alert episode %{x}<br>%{customdata[0]} alert line(s)<br>%{customdata[1]}<extra></extra>")
    ui.style_fig(fig, 340)
    st.plotly_chart(fig, width="stretch")

    st.subheader("Caught per service")
    per = (res.assign(caught=caught, early=res["Result"].eq("Early warning"))
              .groupby("Service").agg(episodes=("Result", "size"), caught=("caught", "sum"), early=("early", "sum"))
              .reset_index())
    per["catch rate"] = (per["caught"] / per["episodes"]).map("{:.0%}".format)
    st.dataframe(per, hide_index=True, width="stretch")

    st.subheader("Every alert episode")
    show = res.assign(**{"Onset (UTC)": res["Onset (UTC)"].dt.strftime("%Y-%m-%d %H:%M")})
    icon = {"Early warning": "🟢 Early warning", "Caught at onset": "🟡 Caught at onset", "Missed": "🔴 Missed"}
    show["Result"] = show["Result"].map(icon)
    st.dataframe(show, hide_index=True, width="stretch")
    missed = res[res["Result"] == "Missed"]
    if not missed.empty:
        top = missed["Message type"].value_counts().head(1)
        st.caption(f"Most misses are **{top.index[0]}** ({top.iloc[0]} of {len(missed)}): single alert lines in a quiet "
                   "service, which look ordinary to minute-level counts. A per-template rule for known-bad message "
                   "types would catch them.")


SEV_COLORS = {"high": ui.STATUS["critical"], "med": ui.STATUS["serious"], "low": ui.STATUS["warning"]}
if source != "synthetic":
    labelled_view(source)
    st.stop()
if not truth:
    st.info("Early-warning lead times need **known failure times**. For **synthetic** they come from "
            "`incident_truth.json`; run `python scripts/gen_synthetic.py --processed`.")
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
