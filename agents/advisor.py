"""Advisor Agent: natural-language Q&A over LogSentinel outputs (owner: Claude Pro B).

Two modes, same tools:
  * gemini : Gemini function-calling loop (REST, stdlib only). Needs GEMINI_API_KEY (or GOOGLE_API_KEY).
             Model: GEMINI_MODEL env, else the newest stable "flash" model the key can see.
  * rules  : keyword intent router + templated answers. Always available, used as fallback.

Every answer follows: What's happening / Why (root cause) / What to do / Confidence / Evidence.

CLI:
  python -m agents.advisor "why is cpu high on auth-service?"            # auto: gemini if key, else rules
  python -m agents.advisor --mode rules --source synthetic "what should I do?"
  python -m agents.advisor --data fixtures "summarise the logs"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PROCESSED, OUTPUTS = ROOT / "data" / "processed", ROOT / "outputs"
FIXTURES = Path(os.environ.get("LOGSENTINEL_FIXTURES_DIR", ROOT / "tests" / "fixtures"))
SEV_RANK = {"high": 0, "med": 1, "low": 2}
TRIGGER_RE = r"deploy|config|reload|batch|restart|autoscal|version|migration|long-running|cron"


# =============================================================================== data access
class DataStore:
    """Lazy, cached access to pipeline files. mode = outputs | fixtures."""

    FILES = {"events": "events.parquet", "metrics": "metrics.parquet", "windows": "windows.parquet",
             "anomalies": "anomalies.json", "incidents": "incidents.json",
             "predictions": "predictions.json", "recommendations": "recommendations.json"}

    def __init__(self, mode: str = "outputs"):
        self.mode = mode
        self._cache: dict[str, pd.DataFrame] = {}

    def path(self, name: str) -> Path:
        f = self.FILES[name]
        if self.mode == "fixtures":
            return FIXTURES / f
        return (PROCESSED if f.endswith(".parquet") else OUTPUTS) / f

    def df(self, name: str) -> pd.DataFrame:
        if name not in self._cache:
            p = self.path(name)
            if not p.exists():
                d = pd.DataFrame()
            elif p.suffix == ".parquet":
                d = pd.read_parquet(p)
            else:
                raw = json.loads(p.read_text(encoding="utf-8"))
                d = pd.DataFrame(raw if isinstance(raw, list) else [raw])
            for c in ("ts", "ts_start", "ts_end", "window_start", "as_of"):
                if c in d.columns:
                    d[c] = pd.to_datetime(d[c], utc=True, errors="coerce")
            self._cache[name] = d
        return self._cache[name]

    def has(self, name: str) -> bool:
        return not self.df(name).empty

    def sources(self) -> list[str]:
        out: list[str] = []
        for n in ("anomalies", "events", "metrics"):
            d = self.df(n)
            if "source" in d:
                out += [s for s in d["source"].dropna().unique() if s not in out]
        return out

    def services(self, source: str | None = None) -> list[str]:
        out: set[str] = set()
        for n in ("events", "metrics", "anomalies"):
            d = self.df(n)
            if "service" in d:
                if source and "source" in d:
                    d = d[d["source"] == source]
                out |= set(d["service"].dropna().unique())
        return sorted(out)


def _iso(ts: Any) -> str | None:
    return None if ts is None or pd.isna(ts) else pd.Timestamp(ts).strftime("%Y-%m-%d %H:%M UTC")


def _ts(x: Any) -> pd.Timestamp:
    """Parse any time string (incl. our ' UTC' suffix) to a UTC Timestamp."""
    t = pd.Timestamp(str(x).replace(" UTC", ""))
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _records(df: pd.DataFrame, cols: list[str], limit: int) -> list[dict]:
    cols = [c for c in cols if c in df.columns]
    out = []
    for r in df[cols].head(limit).to_dict("records"):
        out.append({k: (_iso(v) if isinstance(v, pd.Timestamp) else (None if (isinstance(v, float) and pd.isna(v)) else v))
                    for k, v in r.items()})
    return out


def _filter(df: pd.DataFrame, source: str | None = None, service: str | None = None) -> pd.DataFrame:
    if df.empty:
        return df
    if source and "source" in df:
        df = df[df["source"] == source]
    if service and "service" in df:
        df = df[df["service"].str.lower() == service.lower()]
    return df


# =============================================================================== tools
class Tools:
    """Plain functions over the data. Used by both the rule router and the Gemini loop."""

    def __init__(self, store: DataStore, source: str | None):
        self.s, self.source = store, source

    # -- health / summary
    def get_service_health(self) -> list[dict]:
        preds = _filter(self.s.df("predictions"), self.source)
        anoms = self._real_anoms()
        out = []
        for svc in self.s.services(self.source):
            p = preds[preds["service"] == svc] if not preds.empty else preds
            a = anoms[anoms["service"] == svc] if not anoms.empty else anoms
            row = {"service": svc, "anomalies": int(len(a)),
                   "worst_severity": next((x for x in ("high", "med", "low") if not a.empty and (a["severity"] == x).any()), None)}
            if not p.empty:
                last = p.sort_values("as_of").iloc[-1] if "as_of" in p else p.iloc[-1]
                row.update(risk_level=last.get("risk_level"), risk_score=round(float(last.get("risk_score", 0)), 2),
                           eta_minutes=None if pd.isna(last.get("eta_minutes")) else float(last.get("eta_minutes")),
                           predicted_failure_type=last.get("predicted_failure_type"))
            out.append(row)
        return sorted(out, key=lambda r: (-(r.get("risk_score") or 0), SEV_RANK.get(r["worst_severity"], 9)))

    def get_summary(self) -> dict:
        ev, an = _filter(self.s.df("events"), self.source), _filter(self.s.df("anomalies"), self.source)
        inc = _filter(self.s.df("incidents"), self.source)
        real = self._real_anoms()
        d: dict[str, Any] = {"source": self.source, "log_lines": int(len(ev)), "services": self.s.services(self.source)}
        if not ev.empty:
            d["time_range"] = [_iso(ev["ts"].min()), _iso(ev["ts"].max())]
            d["levels"] = ev["level"].value_counts().to_dict()
        d["anomalies"] = int(len(real))
        d["benign_spikes"] = int((an.get("type", pd.Series(dtype=str)) == "benign_traffic_spike").sum()) if not an.empty else 0
        if not real.empty:
            d["anomalies_by_type"] = real["type"].value_counts().to_dict()
            d["top_anomalies"] = self.get_anomalies(limit=5)
        d["incidents"] = int(len(inc))
        if not inc.empty:
            d["latest_incident"] = self.get_incident("latest")
        return d

    # -- anomalies / incidents / predictions / recommendations
    def _real_anoms(self) -> pd.DataFrame:
        a = _filter(self.s.df("anomalies"), self.source)
        return a[a["type"] != "benign_traffic_spike"] if not a.empty and "type" in a else a

    def get_anomalies(self, service: str | None = None, type: str | None = None, include_benign: bool = False,
                      limit: int = 10) -> list[dict]:
        a = _filter(self.s.df("anomalies"), self.source, service)
        if a.empty:
            return []
        if not include_benign:
            a = a[a["type"] != "benign_traffic_spike"]
        if type:
            a = a[a["type"].str.contains(type, case=False, na=False)]
        a = a.assign(_r=a["severity"].map(SEV_RANK).fillna(9)).sort_values(["_r", "ts_start"])
        recs = _records(a, ["id", "service", "type", "severity", "detector", "score", "ts_start", "ts_end", "lead_time_min"], limit)
        for r, ev in zip(recs, a["evidence"].head(limit) if "evidence" in a else [None] * len(recs)):
            if isinstance(ev, dict):
                r["evidence"] = {"log_samples": (ev.get("log_samples") or [])[:3], "metrics": ev.get("metrics"), "window": ev.get("window")}
        return recs

    def get_incident(self, incident_id: str = "latest") -> dict | None:
        inc = _filter(self.s.df("incidents"), self.source)
        if inc.empty:
            return None
        row = inc.sort_values("ts_start").iloc[-1] if incident_id in (None, "", "latest") else \
            next((r for _, r in inc.iterrows() if str(r.get("incident_id")) == str(incident_id)), None)
        if row is None:
            return None
        keys = ["incident_id", "source", "ts_start", "ts_end", "root_service", "root_cause_hypothesis",
                "affected_services", "anomaly_ids", "confidence"]
        out = {k: (_iso(row[k]) if isinstance(row.get(k), pd.Timestamp) else row.get(k)) for k in keys if k in row}
        tl = row.get("timeline")
        if isinstance(tl, list):
            out["timeline"] = tl[:12]
        return out

    def get_prediction(self, service: str | None = None) -> list[dict]:
        p = _filter(self.s.df("predictions"), self.source, service)
        if p.empty:
            return []
        p = p.sort_values("risk_score", ascending=False)
        return _records(p, ["service", "risk_level", "risk_score", "predicted_failure_type", "eta_minutes",
                            "top_factors", "confidence", "as_of"], 10)

    def get_recommendations(self, target: str | None = None, limit: int = 5) -> list[dict]:
        r = self.s.df("recommendations")
        if r.empty:
            return []
        if target:
            t = target.lower()
            mask = r["target"].astype(str).str.lower().str.contains(t, regex=False)
            if "rationale" in r:
                mask |= r["rationale"].astype(str).str.lower().str.contains(t, regex=False)
            r = r[mask]
        if "priority" in r:
            r = r.sort_values("priority")
        return _records(r, ["id", "target", "action", "steps", "rationale", "evidence_refs", "confidence",
                            "expected_impact", "est_recovery_min", "priority"], limit)

    # -- raw data
    def get_metric(self, service: str, metric: str, start: str | None = None, end: str | None = None) -> dict:
        metric = {"cpu": "cpu_pct", "memory": "mem_pct", "mem": "mem_pct", "latency": "latency_p95_ms",
                  "errors": "error_rate", "error": "error_rate", "traffic": "req_rate"}.get(metric.lower(), metric)
        m = _filter(self.s.df("metrics"), self.source, service)
        if m.empty or metric not in m:
            return {"service": service, "metric": metric, "available": False}
        if start:
            m = m[m["ts"] >= _ts(start)]
        if end:
            m = m[m["ts"] <= _ts(end)]
        s = m.set_index("ts")[metric].dropna()
        if s.empty:
            return {"service": service, "metric": metric, "available": False}
        peak_ts = s.idxmax()
        step = max(1, len(s) // 24)
        return {"service": service, "metric": metric, "available": True,
                "baseline_median": round(float(s.median()), 3), "peak": round(float(s.max()), 3), "peak_at": _iso(peak_ts),
                "last": round(float(s.iloc[-1]), 3), "range": [_iso(s.index.min()), _iso(s.index.max())],
                "samples": [[_iso(t), round(float(v), 3)] for t, v in s.iloc[::step].items()][:30]}

    def search_logs(self, service: str | None = None, keyword: str | None = None, level: str | None = None,
                    start: str | None = None, end: str | None = None, limit: int = 10) -> list[dict]:
        e = _filter(self.s.df("events"), self.source, service)
        if e.empty:
            return []
        if level:
            levels = {"WARN": ["WARN", "ERROR", "FATAL"], "ERROR": ["ERROR", "FATAL"]}.get(level.upper(), [level.upper()])
            e = e[e["level"].isin(levels)]
        if keyword:
            e = e[e["message"].str.contains(keyword, case=False, na=False, regex=True)]
        if start:
            e = e[e["ts"] >= _ts(start)]
        if end:
            e = e[e["ts"] <= _ts(end)]
        return _records(e.sort_values("ts"), ["ts", "service", "level", "message", "entity_id"], int(limit))

    def metric_episode(self, service: str, metric: str) -> dict | None:
        """Peak of a metric and when its climb started (first point above median + 25% of the peak excess)."""
        col = {"cpu": "cpu_pct", "mem": "mem_pct", "latency": "latency_p95_ms", "error": "error_rate"}.get(metric, metric)
        m = _filter(self.s.df("metrics"), self.source, service)
        if m.empty or col not in m:
            return None
        s = m.set_index("ts")[col].dropna().sort_index()
        if s.empty:
            return None
        med, peak_ts = float(s.median()), s.idxmax()
        peak = float(s.loc[peak_ts])
        thr = med + 0.25 * (peak - med)
        before = s.loc[:peak_ts]
        below = before[before <= thr]
        rise = below.index[-1] if not below.empty else before.index[0]
        return {"metric": col, "median": med, "peak": peak, "peak_at": peak_ts, "rise_start": rise}

    def find_triggers(self, service: str | None, before: Any, minutes: int = 90) -> list[dict]:
        """Deploy/config/batch/restart lines shortly before a time: likely root-cause breadcrumbs."""
        if before is None or pd.isna(before):
            return []
        before = pd.Timestamp(before)
        e = _filter(self.s.df("events"), self.source)
        if e.empty:
            return []
        e = e[e["ts"].between(before - pd.Timedelta(minutes=minutes), before + pd.Timedelta(minutes=2))]
        e = e[e["message"].str.contains(TRIGGER_RE, case=False, na=False, regex=True)]
        if service:
            e = e.assign(_own=(e["service"] == service).astype(int)).sort_values(["_own", "ts"], ascending=[False, True])
        return _records(e, ["ts", "service", "level", "message"], 3)


# ---------------------------------------------------------------- Gemini function declarations
TOOL_DECLS = [
    {"name": "get_summary", "description": "Overview of the selected log source: log volume, levels, anomaly counts, top anomalies, latest incident.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "get_service_health", "description": "Per-service health: anomaly count, worst severity, predicted risk level/score/ETA when available.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "get_anomalies", "description": "Detected anomalies sorted by severity, with evidence (log samples, metric snapshot, window).",
     "parameters": {"type": "object", "properties": {
         "service": {"type": "string", "description": "exact service name, optional"},
         "type": {"type": "string", "description": "anomaly type substring e.g. cpu, mem, latency, error_spike, resource_trend"},
         "include_benign": {"type": "boolean", "description": "include benign traffic spikes"},
         "limit": {"type": "integer"}}}},
    {"name": "get_incident", "description": "A correlated incident: root service, root-cause hypothesis, affected services, timeline.",
     "parameters": {"type": "object", "properties": {"incident_id": {"type": "string", "description": "id or 'latest'"}}}},
    {"name": "get_prediction", "description": "Failure-risk predictions per service: risk level/score, failure type, ETA minutes, top contributing factors.",
     "parameters": {"type": "object", "properties": {"service": {"type": "string"}}}},
    {"name": "get_recommendations", "description": "Recommended remediation actions with steps, confidence, expected impact, recovery time, priority.",
     "parameters": {"type": "object", "properties": {"target": {"type": "string", "description": "service name or incident id, optional"},
                                                     "limit": {"type": "integer"}}}},
    {"name": "get_metric", "description": "Statistics and downsampled series for one metric of one service (cpu, memory, latency, errors, traffic).",
     "parameters": {"type": "object", "properties": {
         "service": {"type": "string"}, "metric": {"type": "string", "description": "cpu | memory | latency | errors | traffic"},
         "start": {"type": "string", "description": "ISO time, optional"}, "end": {"type": "string", "description": "ISO time, optional"}},
         "required": ["service", "metric"]}},
    {"name": "search_logs", "description": "Search parsed log lines. Use a regex keyword like 'deploy|config' to find triggers, or level WARN/ERROR.",
     "parameters": {"type": "object", "properties": {
         "service": {"type": "string"}, "keyword": {"type": "string"}, "level": {"type": "string", "description": "WARN or ERROR (includes higher)"},
         "start": {"type": "string"}, "end": {"type": "string"}, "limit": {"type": "integer"}}}},
]

SYSTEM_PROMPT = """You are the LogSentinel Advisor, an SRE assistant that explains system behaviour from historical logs and metrics.
Rules:
- Answer ONLY from tool results. Call tools before answering; never invent services, numbers, times or log lines.
- Cite anomaly ids (AN-...), incident ids and quote 1-3 short log lines verbatim as evidence.
- If a needed output is missing (e.g. no predictions yet), say so and answer with what exists.
- Look for triggers (deploys, config changes, batch jobs) with search_logs before naming a root cause.
- Benign traffic spikes are normal behaviour; say so if asked about them.
- Be concise. Use exactly these markdown sections:
**What's happening** / **Why (root cause)** / **What to do** / **Confidence** (High/Medium/Low + one-line reason) / **Evidence** (bullets).
"""


# =============================================================================== answer object
@dataclass
class Answer:
    text: str
    mode: str                       # gemini | rules
    evidence: list[str] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    note: str | None = None         # e.g. "Gemini unavailable, used rules"


def _fmt(happening: str, why: str, todo: str, confidence: str, evidence: list[str]) -> str:
    ev = "\n".join(f"- {e}" for e in evidence) if evidence else "- (no evidence available)"
    return (f"**What's happening**\n{happening}\n\n**Why (root cause)**\n{why}\n\n**What to do**\n{todo}\n\n"
            f"**Confidence**\n{confidence}\n\n**Evidence**\n{ev}")


# Fallback hints when the Recommendation Agent output does not exist yet (mirrors Codex's playbook)
HINTS = {
    "mem": "Rolling-restart the service to relieve memory pressure; capture a heap dump first; raise memory limits; roll back the last deploy if the leak started after it.",
    "resource_trend": "Act before the trend crosses the limit: restart/scale the service and check the last deploy or config change.",
    "cpu": "Scale out (+2 replicas), enable rate limiting, and revert any recent config change that increased per-request cost.",
    "latency": "Check the downstream dependency's health, raise timeouts with retry/backoff, and shed load if latency keeps climbing.",
    "error": "Inspect the top error template; if errors originate in a dependency (DB pool, upstream timeout) fix that first: increase the pool, kill long-running queries, add a circuit breaker.",
    "volume": "Confirm whether the traffic is legitimate; if errors and latency stay flat, no action is needed beyond monitoring.",
}


def _hint_for(atype: str | None) -> str:
    atype = (atype or "").lower()
    for k, v in HINTS.items():
        if k in atype:
            return v
    return HINTS["error"]


# =============================================================================== rules mode
SERVICE_ALIASES = {"db": "postgres-db", "database": "postgres-db", "postgres": "postgres-db", "gateway": "api-gateway",
                   "auth": "auth-service", "order": "order-service", "orders": "order-service", "payment": "payment-service",
                   "payments": "payment-service", "datanode": "dfs.DataNode", "namenode": "dfs.NameNode",
                   "compute": "nova-compute", "scheduler": "nova-scheduler", "kernel": "RAS KERNEL"}
METRIC_WORDS = [("cpu", ["cpu", "processor"]), ("mem", ["memory", "mem", "heap", "oom", "ram"]),
                ("latency", ["latency", "slow", "response time", "timeout", "lag"]), ("error", ["error", "fail", "5xx", "exception"])]


class RulesAdvisor:
    def __init__(self, tools: Tools):
        self.t = tools

    def _service(self, q: str) -> str | None:
        ql = q.lower()
        for svc in sorted(self.t.s.services(self.t.source), key=len, reverse=True):
            if svc.lower() in ql:
                return svc
        known = set(self.t.s.services(self.t.source))
        for alias, svc in SERVICE_ALIASES.items():
            if re.search(rf"\b{re.escape(alias)}\b", ql) and svc in known:
                return svc
        return None

    def _metric(self, q: str) -> str | None:
        ql = q.lower()
        return next((m for m, words in METRIC_WORDS if any(w in ql for w in words)), None)

    def answer(self, q: str) -> Answer:
        ql = q.lower()
        svc, metric = self._service(q), self._metric(q)
        if re.search(r"what should|recommend|\bfix\b|action|remediat|how do i|next step|prevent", ql):
            return self.what_to_do(svc)
        if re.search(r"risk|predict|going to fail|fail next|eta|forecast", ql):
            return self.at_risk(svc)
        if re.search(r"root cause|incident|what happened|cascade|outage", ql) and not metric:
            return self.root_cause()
        if re.search(r"benign|traffic|false alarm", ql) or (re.search(r"\bspikes?\b", ql) and not metric):
            return self.benign()
        if metric or svc or re.search(r"\bwhy\b", ql):
            return self.why(svc, metric)
        return self.summary()

    # ---- intents
    def summary(self) -> Answer:
        s = self.t.get_summary()
        if not s["log_lines"] and not s["anomalies"]:
            return Answer(_fmt("No pipeline outputs found for this source yet.", "-", "Run `python pipeline.py`.", "Low: no data.", []), "rules")
        top = s.get("top_anomalies", [])
        ev = [f"`{a['id']}` {a['severity']} {a['type']} on {a['service']} at {a['ts_start']}" for a in top[:4]]
        inc = s.get("latest_incident")
        happening = (f"Source **{s['source']}**: {s['log_lines']:,} log lines"
                     + (f" from {s['time_range'][0]} to {s['time_range'][1]}" if s.get("time_range") else "")
                     + f", **{s['anomalies']} anomalies** across {len(s['services'])} services"
                     + (f", {s['benign_spikes']} benign traffic spike(s) explained" if s["benign_spikes"] else "")
                     + (f", **{s['incidents']} correlated incident(s)**." if s["incidents"] else "."))
        if s.get("anomalies_by_type"):
            happening += " By type: " + ", ".join(f"{k} {v}" for k, v in s["anomalies_by_type"].items()) + "."
        why = (f"Latest incident `{inc['incident_id']}`: root service **{inc.get('root_service')}**. {inc.get('root_cause_hypothesis', '')}"
               if inc else "Correlation output not available yet; see the top anomalies below.")
        worst = top[0] if top else None
        todo = (self.what_to_do(inc.get("root_service") if inc else (worst or {}).get("service")).text.split("**What to do**\n")[1].split("\n\n**Confidence**")[0]
                if (inc or worst) else "Nothing urgent.")
        return Answer(_fmt(happening, why, todo, "Medium: summary of detected signals.", ev), "rules", ev)

    def why(self, svc: str | None, metric: str | None) -> Answer:
        anoms = self.t.get_anomalies(service=svc, type=metric if metric else None, limit=5)
        if not anoms and metric and not svc:
            anoms = self.t.get_anomalies(type=metric, limit=5)
        if not anoms and metric == "mem":
            anoms = self.t.get_anomalies(service=svc, type="resource_trend", limit=5)
        episode = self.t.metric_episode(svc, metric) if (svc and metric) else None
        if not anoms and episode:
            # no anomaly of that type: anchor on anomalies of this service closest to the metric's climb
            near = self.t.get_anomalies(service=svc, limit=200)
            if near:
                peak = episode["peak_at"]
                near.sort(key=lambda x: abs((_ts(x["ts_start"]) - peak).total_seconds()))
                anoms = near[:5]
        if not anoms:
            anoms = self.t.get_anomalies(service=svc, limit=5)
        if not anoms:
            who = svc or "this source"
            return Answer(_fmt(f"No anomalies detected for {who}" + (f" related to {metric}" if metric else "") + ".",
                               "Nothing abnormal in the analysed window.", "No action needed; keep monitoring.",
                               "Medium: absence of detected anomalies.", []), "rules")
        a = anoms[0]
        svc = svc or a["service"]
        evidence = [f"`{x['id']}` {x['severity']} **{x['type']}** on {x['service']} {x['ts_start']} → {x.get('ts_end') or ''}" for x in anoms[:3]]
        for line in ((a.get("evidence") or {}).get("log_samples") or [])[:2]:
            evidence.append(f"log: `{line}`")
        metric_txt = ""
        mname = {"cpu": "cpu", "mem": "memory", "latency": "latency", "error": "errors"}.get(metric or "", None)
        if mname:
            m = self.t.get_metric(svc, mname)
            if m.get("available"):
                metric_txt = f" {mname.title()} peaked at **{m['peak']:,}** at {m['peak_at']} vs a median of {m['baseline_median']:,}."
                evidence.append(f"metric {m['metric']}: peak {m['peak']} at {m['peak_at']}, median {m['baseline_median']}")
        happening = f"**{svc}** shows {len(anoms)} anomal{'y' if len(anoms) == 1 else 'ies'}; the most severe is a **{a['severity']} {a['type']}** starting {a['ts_start']}.{metric_txt}"

        # root cause: incident containing this service > trigger lines > anomaly evidence
        why_parts = []
        inc = self.t.get_incident("latest")
        if inc and (svc == inc.get("root_service") or svc in (inc.get("affected_services") or [])):
            why_parts.append(f"Part of incident `{inc['incident_id']}` whose root service is **{inc.get('root_service')}**. {inc.get('root_cause_hypothesis', '')}")
            evidence.append(f"incident `{inc['incident_id']}` root={inc.get('root_service')}")
        start = _ts(a["ts_start"]) if a.get("ts_start") else None
        if episode:  # search for triggers before the metric started climbing, not just before the anomaly
            happening += f" The climb started around {_iso(episode['rise_start'])}."
            start = min(start, episode["rise_start"]) if start is not None else episode["rise_start"]
        trig = self.t.find_triggers(svc, start)
        if trig:
            tr = trig[0]
            why_parts.append(f"A likely trigger precedes it: at {tr['ts']} {tr['service']} logged *\"{tr['message']}\"*.")
            evidence.append(f"trigger log {tr['ts']}: `{tr['message']}`")
        preds = self.t.get_prediction(svc)
        if preds and preds[0].get("top_factors"):
            f = ", ".join(str(x.get("feature")) for x in preds[0]["top_factors"][:3] if isinstance(x, dict))
            why_parts.append(f"Prediction model's top factors: {f}.")
        if not why_parts:
            why_parts.append(f"The {a['type']} was flagged by the `{a['detector']}` detector; no upstream incident or trigger event was found, so the cause is likely local to {svc}.")
        recs = self.t.get_recommendations(svc, limit=2)
        todo = self._recs_text(recs) if recs else f"{_hint_for(metric or a['type'])} *(heuristic: Recommendation Agent output not available yet)*"
        conf = "High: anomaly, metric and trigger evidence agree." if trig and len(anoms) > 1 else \
            "Medium: anomaly evidence only." if not trig else "Medium: single anomaly with a plausible trigger."
        return Answer(_fmt(happening, " ".join(why_parts), todo, conf, evidence), "rules", evidence)

    def root_cause(self) -> Answer:
        inc = self.t.get_incident("latest")
        if not inc:
            ans = self.why(None, None)
            ans.note = "No correlated incidents yet (Correlation Agent output missing); explained the most severe anomaly instead."
            return ans
        ev = [f"incident `{inc['incident_id']}` {inc.get('ts_start')} → {inc.get('ts_end')}, confidence {inc.get('confidence')}"]
        for item in (inc.get("timeline") or [])[:6]:
            if isinstance(item, dict):
                ev.append(f"{item.get('ts')} · {item.get('service')} · {item.get('event')}")
        affected = ", ".join(inc.get("affected_services") or [])
        start = _ts(inc["ts_start"]) if inc.get("ts_start") else None
        trig = self.t.find_triggers(inc.get("root_service"), start)
        why = f"Root service **{inc.get('root_service')}**. {inc.get('root_cause_hypothesis', '')}"
        if trig:
            why += f" Trigger: at {trig[0]['ts']} {trig[0]['service']} logged *\"{trig[0]['message']}\"*."
            ev.append(f"trigger log: `{trig[0]['message']}`")
        recs = self.t.get_recommendations(inc.get("incident_id")) or self.t.get_recommendations(inc.get("root_service"))
        todo = self._recs_text(recs) if recs else _hint_for("error") + " *(heuristic)*"
        happening = f"Incident `{inc['incident_id']}` started {inc.get('ts_start')} and affected **{affected}**."
        conf = f"{'High' if (inc.get('confidence') or 0) >= 0.7 else 'Medium'}: correlation confidence {inc.get('confidence')}."
        return Answer(_fmt(happening, why, todo, conf, ev), "rules", ev)

    def at_risk(self, svc: str | None) -> Answer:
        preds = self.t.get_prediction(svc)
        if not preds:
            health = [h for h in self.t.get_service_health() if h["anomalies"]]
            ev = [f"{h['service']}: {h['anomalies']} anomalies, worst {h['worst_severity']}" for h in health[:5]]
            return Answer(_fmt("Predictions are not available yet (Prediction Agent output missing).",
                               "Using detected anomalies as a proxy: services with the most severe recent anomalies are most at risk.",
                               "Review the services listed under Evidence first.", "Low: proxy without a model.", ev),
                          "rules", ev, note="predictions.json missing")
        hi = [p for p in preds if p.get("risk_level") in ("High", "Medium")] or preds[:3]
        ev = [f"{p['service']}: **{p['risk_level']}** ({p['risk_score']:.2f}), {p.get('predicted_failure_type')}"
              + (f", ETA ~{p['eta_minutes']:.0f} min" if p.get("eta_minutes") else "") for p in hi]
        top = hi[0]
        factors = ", ".join(str(f.get("feature")) for f in (top.get("top_factors") or [])[:3] if isinstance(f, dict))
        recs = self.t.get_recommendations(top["service"], limit=2)
        return Answer(_fmt(f"{len([p for p in preds if p.get('risk_level') == 'High'])} service(s) at **High** risk; most urgent: **{top['service']}**"
                           + (f", estimated failure in ~{top['eta_minutes']:.0f} min" if top.get("eta_minutes") else "") + ".",
                           f"Predicted failure type `{top.get('predicted_failure_type')}`; driven by {factors or 'n/a'}.",
                           self._recs_text(recs) if recs else _hint_for(top.get("predicted_failure_type")) + " *(heuristic)*",
                           f"{'High' if (top.get('confidence') or 0) >= 0.7 else 'Medium'}: model confidence {top.get('confidence')}.", ev),
                      "rules", ev)

    def what_to_do(self, svc: str | None) -> Answer:
        recs = self.t.get_recommendations(svc, limit=3) or (self.t.get_recommendations(limit=3) if svc is None else [])
        if recs:
            ev = [f"`{r['id']}` → {r.get('target')}: refs {', '.join(map(str, r.get('evidence_refs') or []))}" for r in recs]
            top = recs[0]
            return Answer(_fmt(f"Top priority: **{top['action']}** on {top.get('target')}.", top.get("rationale") or "-",
                               self._recs_text(recs), f"{'High' if (top.get('confidence') or 0) >= 0.7 else 'Medium'}: confidence {top.get('confidence')}.", ev),
                          "rules", ev)
        anoms = self.t.get_anomalies(service=svc, limit=3)
        if not anoms:
            return Answer(_fmt("Nothing abnormal detected" + (f" for {svc}" if svc else "") + ".", "-", "No action needed.", "Medium.", []), "rules")
        a = anoms[0]
        ev = [f"`{x['id']}` {x['severity']} {x['type']} on {x['service']} at {x['ts_start']}" for x in anoms]
        return Answer(_fmt(f"Most severe open issue: **{a['severity']} {a['type']}** on **{a['service']}**.",
                           "See the anomaly evidence below.",
                           f"{_hint_for(a['type'])} *(heuristic: Recommendation Agent output not available yet)*",
                           "Medium: heuristic playbook.", ev), "rules", ev)

    def benign(self) -> Answer:
        b = self.t.get_anomalies(type="benign", include_benign=True, limit=5)
        if not b:
            return Answer(_fmt("No benign traffic spikes were classified for this source.", "-", "-", "Medium.", []), "rules")
        ev = [f"`{x['id']}` {x['service']} {x['ts_start']} → {x.get('ts_end')}" for x in b]
        return Answer(_fmt(f"{len(b)} traffic spike(s) were classified as **benign**.",
                           "Request/log volume rose sharply but error rate and latency stayed at baseline, which is consistent with legitimate load (e.g. a marketing push).",
                           "No action; keep monitoring. These are deliberately not raised as incidents.", "High: errors and latency stayed flat.", ev), "rules", ev)

    @staticmethod
    def _recs_text(recs: list[dict]) -> str:
        out = []
        for i, r in enumerate(recs, 1):
            steps = r.get("steps") or []
            meta = []
            if r.get("confidence") is not None:
                meta.append(f"confidence {float(r['confidence']):.0%}")
            if r.get("est_recovery_min") is not None:
                meta.append(f"~{r['est_recovery_min']} min to recover")
            if r.get("expected_impact"):
                meta.append(str(r["expected_impact"]))
            out.append(f"{i}. **{r.get('action')}** ({r.get('target')}): {'; '.join(meta)}")
            out += [f"   - {s}" for s in steps[:4]]
        return "\n".join(out)


# =============================================================================== Gemini mode
class GeminiError(RuntimeError):
    pass


API = "https://generativelanguage.googleapis.com/v1beta"
_MODEL_CACHE: dict[str, str] = {}


def _api_key(explicit: str | None = None) -> str | None:
    return explicit or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


class GeminiBusy(GeminiError):
    """429 / 5xx after retries: try another model."""


def _http(method: str, url: str, key: str, body: dict | None = None, timeout: int = 90, retries: int = 2) -> dict:
    data = None if body is None else json.dumps(body).encode()
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, method=method, data=data,
                                     headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:400]
            if e.code in (429, 500, 502, 503, 504):
                if attempt < retries:
                    time.sleep(2 * (attempt + 1) ** 2)  # 2s, 8s
                    continue
                raise GeminiBusy(f"HTTP {e.code}: {detail}") from None
            raise GeminiError(f"HTTP {e.code}: {detail}") from None
        except (TimeoutError, OSError) as e:  # read timeouts / dropped connections (URLError is an OSError)
            if attempt < retries:
                time.sleep(2)
                continue
            raise GeminiBusy(f"network/timeout: {getattr(e, 'reason', e)}") from None
    raise GeminiError("unreachable")


def _debug(msg: str) -> None:
    if os.environ.get("ADVISOR_DEBUG"):
        print(f"[advisor] {msg}", file=sys.stderr, flush=True)


def _version_key(name: str) -> tuple:
    nums = re.findall(r"\d+(?:\.\d+)?", name.split("/")[-1])
    return tuple(float(n) for n in nums[:1]) or (0.0,)


def candidate_models(key: str) -> list[str]:
    """Models to try in order. GEMINI_MODEL env (if set) first; then stable Flash models newest-first,
    then lite/preview Flash variants as overload fallbacks; a safe default if listing fails."""
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]
    pinned = [os.environ["GEMINI_MODEL"]] if os.environ.get("GEMINI_MODEL") else []
    cands: list[str] = []
    try:
        data = _http("GET", f"{API}/models?pageSize=200", key, timeout=20, retries=1)
        names = [m["name"].split("/")[-1] for m in data.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        bad = r"image|tts|live|audio|thinking|embedding|robotics|computer"
        stable = [n for n in names if "flash" in n and not re.search(bad + r"|lite|exp|preview|\d{3,}", n)]
        backup = [n for n in names if "flash" in n and not re.search(bad, n) and n not in stable]
        order = lambda n: (_version_key(n), -len(n))  # noqa: E731
        cands = sorted(stable, key=order, reverse=True) + sorted(backup, key=order, reverse=True)
    except GeminiError:
        pass
    out = list(dict.fromkeys(pinned + cands[:4] + ["gemini-2.5-flash"]))
    _MODEL_CACHE[key] = out
    return out


def resolve_model(key: str) -> str:
    return candidate_models(key)[0]


_WORKING_MODEL: dict[str, str] = {}  # api key -> model that last answered (tried first next time)


class GeminiAdvisor:
    MAX_TURNS = 6
    MAX_TOOL_CHARS = 6000
    BUDGET_S = float(os.environ.get("ADVISOR_BUDGET_S", "75"))  # whole-answer time budget

    def __init__(self, tools: Tools, api_key: str, model: str | None = None):
        self.t, self.key = tools, api_key
        self.models = [model] if model else candidate_models(api_key)
        self.model = self.models[0]
        self.fns: dict[str, Callable[..., Any]] = {d["name"]: getattr(tools, d["name"]) for d in TOOL_DECLS}
        self._deadline = 0.0

    def _remaining(self) -> float:
        left = self._deadline - time.time()
        if left <= 3:
            raise GeminiBusy(f"time budget of {self.BUDGET_S:.0f}s exhausted")
        return left

    def answer(self, question: str, history: list[dict] | None = None) -> Answer:
        """Try each candidate model (last working one first); move on when one is overloaded or missing."""
        errors = []
        self._deadline = time.time() + self.BUDGET_S
        sticky = _WORKING_MODEL.get(self.key)
        order = ([sticky] if sticky in self.models else []) + [m for m in self.models if m != sticky]
        last: Exception | None = None
        for m in order:
            try:
                ans = self._answer(question, history, m)
                self.model = m
                _WORKING_MODEL[self.key] = m
                if errors:
                    ans.note = f"Fell back to {m} ({'; '.join(errors)})"
                return ans
            except GeminiBusy as e:
                errors.append(f"{m} busy")
                last = e
                if "budget" in str(e):
                    break
            except GeminiError as e:
                if "HTTP 404" in str(e):
                    errors.append(f"{m} not found")
                    last = e
                    continue
                raise
        raise GeminiError(f"all models failed: {', '.join(errors)} (last: {last})")

    def _context(self) -> str:
        s = self.t.s
        avail = [n for n in ("anomalies", "incidents", "predictions", "recommendations", "events", "metrics") if s.has(n)]
        missing = [n for n in ("incidents", "predictions", "recommendations") if n not in avail]
        try:  # prefetched overview so the model needs fewer tool rounds
            health = json.dumps(self.t.get_service_health(), default=str)[:1500]
        except Exception:
            health = "n/a"
        return (f"\nContext: selected log source = '{self.t.source}'. Services: {', '.join(s.services(self.t.source)) or 'unknown'}. "
                f"Available outputs: {', '.join(avail) or 'none'}"
                + (f"; NOT yet available (don't call their tools): {', '.join(missing)}" if missing else "")
                + f". Data is historical; 'now' means the end of the data.\nService health snapshot: {health}\n"
                "Be efficient: usually 2-4 tool calls are enough. Request several tools in parallel in one turn.")

    def _answer(self, question: str, history: list[dict] | None, model: str) -> Answer:
        contents: list[dict] = []
        for h in (history or [])[-6:]:  # short chat memory: prior Q/A text only
            contents.append({"role": "user" if h["role"] == "user" else "model", "parts": [{"text": h["text"][:2000]}]})
        contents.append({"role": "user", "parts": [{"text": question}]})
        body_base = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT + self._context()}]},
            "tools": [{"functionDeclarations": TOOL_DECLS}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048},
        }
        calls_log: list[dict] = []
        url = f"{API}/models/{model}:generateContent"
        for turn in range(self.MAX_TURNS):
            body = {**body_base, "contents": contents}
            if turn == self.MAX_TURNS - 1:  # last turn: no more tools, must answer with what it has
                body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
                contents.append({"role": "user", "parts": [{"text": "Stop calling tools. Write the final answer now in the required 5-section format using the evidence gathered."}]})
            t0 = time.time()
            resp = _http("POST", url, self.key, body, timeout=int(min(40, self._remaining())), retries=1)
            _debug(f"{model} turn {turn + 1}: {time.time() - t0:.1f}s, usage={resp.get('usageMetadata', {}).get('totalTokenCount')}")
            cands = resp.get("candidates") or []
            if not cands:
                raise GeminiError(f"no candidates (promptFeedback={resp.get('promptFeedback')})")
            content = cands[0].get("content") or {}
            parts = content.get("parts") or []
            fcalls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not fcalls:
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if not text:
                    raise GeminiError(f"empty response (finishReason={cands[0].get('finishReason')})")
                return Answer(text, f"gemini · {model}", tool_calls=calls_log)
            contents.append(content)  # keep model turn verbatim (preserves thought signatures)
            responses = []
            for fc in fcalls:
                name, args = fc.get("name"), fc.get("args") or {}
                try:
                    result = self.fns[name](**args) if name in self.fns else {"error": f"unknown tool {name}"}
                except Exception as e:  # bad args from the model -> tell it, don't crash
                    result = {"error": f"{e.__class__.__name__}: {e}"}
                payload = json.dumps(result, default=str)
                if len(payload) > self.MAX_TOOL_CHARS:
                    payload = payload[: self.MAX_TOOL_CHARS] + '..."(truncated)"'
                calls_log.append({"tool": name, "args": args, "chars": len(payload)})
                _debug(f"  tool {name}({json.dumps(args)}) -> {len(payload)} chars")
                fr = {"name": name, "response": {"result": payload}}
                if fc.get("id"):
                    fr["id"] = fc["id"]
                responses.append({"functionResponse": fr})
            contents.append({"role": "user", "parts": responses})
        raise GeminiError(f"tool-call loop did not finish within {self.MAX_TURNS} turns; calls: "
                          + ", ".join(c["tool"] for c in calls_log))


# =============================================================================== facade
class Advisor:
    """Entry point for the dashboard and CLI.

    advisor = Advisor(source="synthetic", data_mode="outputs", mode="auto", api_key=None)
    ans = advisor.answer("why is cpu high?")   -> Answer(text, mode, evidence, tool_calls, note)
    """

    def __init__(self, source: str | None = None, data_mode: str = "outputs", mode: str = "auto",
                 api_key: str | None = None, model: str | None = None):
        self.store = DataStore(data_mode)
        srcs = self.store.sources()
        self.source = source or ("synthetic" if "synthetic" in srcs else (srcs[0] if srcs else None))
        self.tools = Tools(self.store, self.source)
        self.rules = RulesAdvisor(self.tools)
        self.key = _api_key(api_key)
        self.mode = mode
        self.model = model
        self._gemini: GeminiAdvisor | None = None

    @property
    def llm_ready(self) -> bool:
        return self.mode != "rules" and bool(self.key)

    def answer(self, question: str, history: list[dict] | None = None) -> Answer:
        if self.llm_ready:
            try:
                if self._gemini is None:
                    self._gemini = GeminiAdvisor(self.tools, self.key, self.model)
                return self._gemini.answer(question, history)
            except GeminiError as e:
                if self.mode == "gemini":
                    raise
                ans = self.rules.answer(question)
                ans.note = f"Gemini unavailable ({e}); answered with rules."
                return ans
        return self.rules.answer(question)


def answer(question: str, **kw) -> Answer:
    return Advisor(**kw).answer(question)


def main() -> None:
    ap = argparse.ArgumentParser(description="LogSentinel Advisor")
    ap.add_argument("question", nargs="+")
    ap.add_argument("--source", default=None)
    ap.add_argument("--data", default="outputs", choices=["outputs", "fixtures"])
    ap.add_argument("--mode", default="auto", choices=["auto", "gemini", "rules"])
    ap.add_argument("--model", default=None, help="override Gemini model id")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    adv = Advisor(source=args.source, data_mode=args.data, mode=args.mode, model=args.model)
    ans = adv.answer(" ".join(args.question))
    print(f"[mode: {ans.mode}] [source: {adv.source}]" + (f"\n[note: {ans.note}]" if ans.note else ""))
    if ans.tool_calls:
        print("[tools: " + ", ".join(f"{c['tool']}({json.dumps(c['args'])})" for c in ans.tool_calls) + "]")
    print()
    print(ans.text)


if __name__ == "__main__":
    main()
