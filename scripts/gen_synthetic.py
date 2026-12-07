"""Synthetic multi-service dataset with ground truth (owner: Claude Pro B).

Generates 24 h of 1-minute metrics + JSONL application logs for 5 microservices
and injects 4 scripted scenarios (see SCENARIOS / incident_truth.json):

  S1 10:00-10:30  benign traffic spike (gateway + order)      -> NOT an incident
  S2 14:00-15:35  memory leak in order-service -> OOM + restart
  S3 19:00-19:15  postgres-db pool exhaustion cascading to payment -> order -> gateway
  S4 21:00-21:20  CPU saturation in auth-service -> latency spike -> outage

Outputs (relative to repo root):
  data/raw/synthetic/app_logs.jsonl
  data/raw/synthetic/metrics.csv          (contract columns + label, scenario)
  data/raw/synthetic/incident_truth.json
  data/processed/metrics.parquet          (only with --processed; contract columns only)

Labels: label=1 marks ABNORMAL lines/rows (S2-S4 windows). S1 rows carry
scenario="S1" but label=0, because a benign spike is normal behaviour.

Usage:  python scripts/gen_synthetic.py [--seed 42] [--date 2026-12-08] [--processed]
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT_RAW = ROOT / "data" / "raw" / "synthetic"
OUT_PROCESSED = ROOT / "data" / "processed"

MINUTES = 24 * 60
LOG_SAMPLE_FRAC = 0.025  # fraction of requests that produce an access-log line

# Baseline profile per service: requests/min at peak, cpu %, mem %, p95 latency ms, error rate
SERVICES: dict[str, dict] = {
    "api-gateway":     dict(req=600, cpu=22, mem=48, lat=120, err=0.004, replicas=3),
    "auth-service":    dict(req=300, cpu=18, mem=42, lat=80,  err=0.003, replicas=2),
    "order-service":   dict(req=250, cpu=20, mem=40, lat=90,  err=0.003, replicas=3),
    "payment-service": dict(req=120, cpu=15, mem=45, lat=150, err=0.004, replicas=2),
    "postgres-db":     dict(req=400, cpu=25, mem=62, lat=15,  err=0.001, replicas=1),
}

# Normal access-log templates per service: (method/path or verb, message format)
OK_TEMPLATES = {
    "api-gateway": [
        "GET /api/orders {status} in {ms}ms",
        "POST /api/orders {status} in {ms}ms",
        "GET /api/profile {status} in {ms}ms",
    ],
    "auth-service": [
        "Token validated for user u{n} in {ms}ms",
        "Login succeeded for user u{n} in {ms}ms",
    ],
    "order-service": [
        "Order ord-{n} created in {ms}ms",
        "Fetched order ord-{n} in {ms}ms",
    ],
    "payment-service": [
        "Payment pay-{n} authorized in {ms}ms",
        "Refund pay-{n} processed in {ms}ms",
    ],
    "postgres-db": [
        "Query executed in {ms}ms rows={rows}",
        "Transaction committed in {ms}ms",
    ],
}
# Operation name per OK template (same order), used for "Slow response" WARN lines
OK_OPS = {
    "api-gateway": ["GET /api/orders", "POST /api/orders", "GET /api/profile"],
    "auth-service": ["POST /auth/token", "POST /auth/login"],
    "order-service": ["POST /orders", "GET /orders/{id}"],
    "payment-service": ["POST /payments/authorize", "POST /payments/refund"],
    "postgres-db": ["SELECT orders", "COMMIT"],
}
BASE_ERROR_TEMPLATES = {
    "api-gateway": "GET /api/orders 500 Internal Server Error in {ms}ms",
    "auth-service": "Token validation failed: unexpected error in {ms}ms",
    "order-service": "Failed to create order ord-{n}: validation error",
    "payment-service": "Payment pay-{n} failed: provider error code PX-{code}",
    "postgres-db": "ERROR: deadlock detected on relation orders",
}
OK_STATUS = {"api-gateway": [200, 201, 200], "auth-service": [200, 200],
             "order-service": [201, 200], "payment-service": [200, 200], "postgres-db": [None, None]}
BACKGROUND = [  # (every_n_minutes, level, message)
    (5, "INFO", "Health check OK"),
    (15, "INFO", "Cache refreshed (entries={n})"),
    (30, "DEBUG", "Connection pool stats active={a}/50 idle={i}"),
]


def hm(h: int, m: int = 0) -> int:
    return h * 60 + m


@dataclass
class State:
    """Per (service, minute) values after scenario overrides."""
    req: float
    cpu: float
    mem: float
    lat: float
    err: float
    label: int = 0
    scenario: str | None = None
    error_template: str | None = None
    error_status: int | None = None
    error_level: str = "ERROR"
    extra_logs: list = field(default_factory=list)  # (level, message, status, latency)


def diurnal(t: int) -> float:
    h = t / 60
    return 0.35 + 0.65 * math.exp(-(((h - 14) / 5) ** 2)) + 0.08 * math.exp(-(((h - 9) / 1.5) ** 2))


def baseline(svc: str, t: int, rng: np.random.Generator) -> State:
    p = SERVICES[svc]
    load = diurnal(t)
    return State(
        req=max(1.0, p["req"] * load * (1 + rng.normal(0, 0.05))),
        cpu=float(np.clip(p["cpu"] + 30 * load + rng.normal(0, 2), 1, 100)),
        mem=float(np.clip(p["mem"] + 3 * load + rng.normal(0, 1.0), 1, 100)),
        lat=max(1.0, p["lat"] * (1 + 0.3 * load) * (1 + rng.normal(0, 0.06))),
        err=max(0.0, p["err"] * (1 + rng.normal(0, 0.3))),
    )


# ----------------------------------------------------------------------------- scenarios
def apply_scenarios(svc: str, t: int, s: State, rng: np.random.Generator) -> State:
    # ---- S1: benign traffic spike 10:00-10:30 on gateway + order (ramps 5 min each side)
    if svc in ("api-gateway", "order-service") and hm(10) <= t <= hm(10, 30):
        ramp = min(1.0, (t - hm(10)) / 5, (hm(10, 30) - t) / 5 + 0.2)
        mult = 1 + 2.0 * max(0.0, ramp)
        s.req *= mult
        s.cpu = min(100, s.cpu + 12 * max(0.0, ramp))
        s.scenario = "S1"
        if svc == "api-gateway" and t == hm(10, 2):
            s.extra_logs.append(("INFO", "Autoscaler: request rate 3.1x baseline, within capacity (no action)", None, None))

    # ---- S2: memory leak in order-service after deploy, OOM at 15:35
    s2_start, s2_fail = hm(14), hm(15, 35)
    if svc == "order-service":
        if t == hm(13, 55):
            s.extra_logs.append(("INFO", "Deployed order-service version 3.2.7 (build 4f2c9e1)", None, None))
        if s2_start <= t < s2_fail:
            frac = (t - s2_start) / (s2_fail - s2_start)
            s.mem = 40 + (97 - 40) * frac + rng.normal(0, 0.5)
            s.cpu = min(100, s.cpu + 0.3 * (s.mem - 40))
            if t >= hm(15):
                s.lat *= 1 + 8 * ((t - hm(15)) / 35) ** 2
            if t >= hm(15, 15):
                s.err = 0.003 + 0.12 * (t - hm(15, 15)) / 20
                s.error_template = "Request timed out after {ms}ms (GC overhead limit approaching)"
                s.error_status = 504
            for _ in range(rng.poisson(max(0.0, (s.mem - 55) / 8))):
                pause = int(50 + 15 * max(0.0, s.mem - 55) ** 1.4 + rng.normal(0, 20))
                s.extra_logs.append(("WARN", f"GC pause {pause}ms (heap used {s.mem:.0f}%)", None, None))
            s.label, s.scenario = 1, "S2"
        elif t == s2_fail:
            s.mem, s.err, s.lat = 97.5, 0.95, s.lat * 12
            s.extra_logs += [
                ("FATAL", "java.lang.OutOfMemoryError: Java heap space", None, None),
                ("ERROR", "Process killed by OOM killer (exit code 137)", None, None),
            ]
            s.error_template, s.error_status = "Service unavailable: process restarting", 503
            s.label, s.scenario = 1, "S2"
        elif s2_fail < t <= s2_fail + 2:
            s.mem, s.err = 38 + rng.normal(0, 1), 0.4 if t == s2_fail + 1 else 0.05
            if t == s2_fail + 1:
                s.extra_logs.append(("INFO", "Service restarted (exit code 137), warming up", None, None))
            s.error_template, s.error_status = "Service unavailable: process restarting", 503
            s.label, s.scenario = 1, "S2"
    if svc == "api-gateway" and s2_fail <= t <= s2_fail + 2:
        s.err = 0.35 if t < s2_fail + 2 else 0.05
        s.error_template, s.error_status = "POST /api/orders 502 Bad Gateway upstream=order-service in {ms}ms", 502
        s.label, s.scenario = 1, "S2"

    # ---- S3: DB connection-pool exhaustion cascade, outage 19:15, recovery 19:25
    s3_start, s3_out, s3_end = hm(19), hm(19, 15), hm(19, 25)
    if svc == "postgres-db" and t == hm(18, 58):
        s.extra_logs.append(("WARN", "Long-running query detected: batch-job pid=4412 holding 38 connections", None, 41000.0))
    cascade = {  # service -> (onset offset min, error template, status, latency target ms)
        "postgres-db":     (0, "Connection pool exhausted (active=50/50, waiting={w})", None, 900),
        "payment-service": (1, "Could not acquire DB connection within 5000ms", 500, 5000),
        "order-service":   (2, "Upstream timeout calling payment-service after 3000ms", 504, 3200),
        "api-gateway":     (3, "POST /api/orders 504 Gateway Timeout upstream=order-service in {ms}ms", 504, 3500),
    }
    if svc in cascade:
        onset, tpl, status, lat_target = cascade[svc]
        if s3_start + onset <= t < s3_end:
            prog = min(1.0, (t - s3_start - onset + 1) / 6)
            s.lat = s.lat + (lat_target - s.lat) * prog
            base_err = {"postgres-db": 0.25, "payment-service": 0.3, "order-service": 0.3, "api-gateway": 0.2}[svc]
            s.err = base_err + (0.3 if t >= s3_out else 0.15 * prog)
            if svc == "api-gateway" and t >= s3_out:
                s.err = 0.9
            if svc == "postgres-db":
                s.cpu = min(100, s.cpu + 35)
                s.mem = min(100, s.mem + 8)
            s.error_template, s.error_status = tpl, status
            s.label, s.scenario = 1, "S3"
        if svc == "postgres-db" and t == s3_end:
            s.extra_logs.append(("INFO", "Analytics query pid=4412 terminated; connection pool recovered (active=12/50)", None, None))

    # ---- S4: auth-service CPU saturation after config change, outage 21:20-21:28
    s4_start, s4_out, s4_rec = hm(21), hm(21, 20), hm(21, 28)
    if svc == "auth-service":
        if t == hm(20, 58):
            s.extra_logs.append(("INFO", "Config reloaded: bcrypt_cost=14 (was 10) by deploy v1.9.0", None, None))
        if s4_start <= t < s4_out:
            frac = (t - s4_start) / (s4_out - s4_start)
            s.cpu = float(np.clip(s.cpu + (99 - s.cpu) * frac + rng.normal(0, 1), 1, 100))
            s.lat = 80 * (2500 / 80) ** frac
            s.err = 0.003 + 0.15 * frac
            s.error_template, s.error_status = "Token validation timed out after {ms}ms", 504
            busy = int(60 + 140 * frac)
            if rng.random() < 0.3 + frac:
                s.extra_logs.append(("WARN", f"Thread pool saturation: {busy}/200 workers busy", None, None))
            s.label, s.scenario = 1, "S4"
        elif s4_out <= t < s4_rec:
            s.cpu, s.lat, s.err = 99.0, 5000.0, 0.85
            s.error_template, s.error_status = "Token validation timed out after {ms}ms", 503
            if t == s4_out:
                s.extra_logs.append(("ERROR", "Health check failed: auth-service not responding (3/3 probes)", None, None))
            s.label, s.scenario = 1, "S4"
        elif s4_rec <= t < s4_rec + 2:
            if t == s4_rec:
                s.extra_logs.append(("INFO", "Autoscaler added 2 replicas (auth-service 2 -> 4)", None, None))
            s.cpu, s.lat, s.err = 60.0, 300.0, 0.05
            s.label, s.scenario = 1, "S4"
    if svc == "api-gateway" and s4_out <= t < s4_rec:
        s.err = 0.6
        s.error_template, s.error_status = "GET /api/profile 503 Service Unavailable upstream=auth-service in {ms}ms", 503
        s.label, s.scenario = 1, "S4"

    s.err = float(np.clip(s.err, 0, 1))
    s.cpu = float(np.clip(s.cpu, 0, 100))
    s.mem = float(np.clip(s.mem, 0, 100))
    return s


INCIDENT_TRUTH = [
    dict(scenario="S1", type="benign_traffic_spike", is_incident=False,
         root_service="api-gateway", affected_services=["api-gateway", "order-service"],
         start="10:00", failure=None, end="10:30",
         description="Marketing push: request rate 3x on gateway/order; error rate and latency stay flat."),
    dict(scenario="S2", type="memory_exhaustion", is_incident=True,
         root_service="order-service", affected_services=["order-service", "api-gateway"],
         start="14:00", failure="15:35", end="15:37",
         description="Memory leak after deploy 3.2.7: heap 40->97%, GC pauses, latency rises from 15:00, OOM kill + restart at 15:35."),
    dict(scenario="S3", type="error_cascade", is_incident=True,
         root_service="postgres-db",
         affected_services=["postgres-db", "payment-service", "order-service", "api-gateway"],
         start="19:00", failure="19:15", end="19:25",
         description="batch-job holds DB connections -> pool exhausted at 19:00 -> payment (+1m) -> order (+2m) -> gateway 5xx (+3m); outage 19:15."),
    dict(scenario="S4", type="cpu_saturation", is_incident=True,
         root_service="auth-service", affected_services=["auth-service", "api-gateway"],
         start="21:00", failure="21:20", end="21:29",
         description="Config change bcrypt_cost 10->14: CPU to 99%, p95 80->2500ms, errors climb; outage 21:20-21:28 until autoscaler adds replicas."),
]


# ----------------------------------------------------------------------------- generation
def generate(seed: int, day: datetime) -> tuple[pd.DataFrame, list[dict], list[dict]]:
    rng = np.random.default_rng(seed)
    metric_rows: list[dict] = []
    logs: list[dict] = []
    hosts = {svc: [f"{svc}-{rng.integers(0x1000, 0xffff):x}-{i}" for i in range(p["replicas"])]
             for svc, p in SERVICES.items()}
    counter = 0

    def log(svc, t, level, msg, status=None, latency=None, req_id=None, st: State | None = None, sec=None):
        nonlocal counter
        counter += 1
        ts = day + timedelta(minutes=t, seconds=float(sec if sec is not None else rng.uniform(0, 60)))
        logs.append(dict(
            ts=ts, service=svc, host=str(rng.choice(hosts[svc])), level=level, message=msg,
            request_id=req_id or f"req-{rng.integers(0, 2**32):08x}",
            latency_ms=None if latency is None else round(float(latency), 1),
            status=status, label=st.label if st else 0, scenario=st.scenario if st else None,
        ))

    for t in range(MINUTES):
        states: dict[str, State] = {}
        for svc in SERVICES:
            st = apply_scenarios(svc, t, baseline(svc, t, rng), rng)
            states[svc] = st
            metric_rows.append(dict(
                ts=day + timedelta(minutes=t), source="synthetic", service=svc,
                cpu_pct=round(st.cpu, 2), mem_pct=round(st.mem, 2), latency_p95_ms=round(st.lat, 1),
                req_rate=round(st.req, 1), error_rate=round(st.err, 4), label=st.label, scenario=st.scenario,
            ))

            # access-log lines sampled from traffic
            base_lat = SERVICES[svc]["lat"]
            median = st.lat / 1.93  # lognormal sigma=0.4 -> p95 = median * 1.93
            for _ in range(rng.poisson(st.req * LOG_SAMPLE_FRAC)):
                ms = float(rng.lognormal(math.log(median), 0.4))
                n = int(rng.integers(1000, 99999))
                if rng.random() < st.err:
                    tpl = st.error_template or BASE_ERROR_TEMPLATES[svc]
                    msg = tpl.format(ms=int(ms), n=n, code=int(rng.integers(100, 999)), w=int(rng.integers(5, 120)))
                    status = st.error_status if st.error_template else (500 if svc != "postgres-db" else None)
                    log(svc, t, st.error_level, msg, status, ms, st=st)
                else:
                    idx = int(rng.integers(0, len(OK_TEMPLATES[svc])))
                    status = OK_STATUS[svc][idx]
                    if ms > 4 * base_lat:
                        msg = f"Slow response: {OK_OPS[svc][idx]} took {int(ms)}ms"
                        log(svc, t, "WARN", msg, status, ms, st=st)
                    else:
                        msg = OK_TEMPLATES[svc][idx].format(status=status, ms=int(ms), n=n, rows=int(rng.integers(1, 500)))
                        log(svc, t, "INFO", msg, status, ms, st=st)

            for level, msg, status, lat in st.extra_logs:
                log(svc, t, level, msg, status, lat, st=st)
            for every, level, msg in BACKGROUND:
                if t % every == 0:
                    log(svc, t, level, msg.format(n=int(rng.integers(500, 5000)), a=int(rng.integers(3, 20)),
                                                  i=int(rng.integers(5, 30))), st=None)

        # S3: shared request ids across the call chain so A can link entities
        if hm(19, 3) <= t < hm(19, 25):
            for _ in range(3):
                rid = f"req-{rng.integers(0, 2**32):08x}"
                sec = float(rng.uniform(0, 50))
                log("payment-service", t, "ERROR", "Could not acquire DB connection within 5000ms", 500, 5000, rid, states["payment-service"], sec)
                log("order-service", t, "ERROR", "Upstream timeout calling payment-service after 3000ms", 504, 3000, rid, states["order-service"], sec + 3.0)
                log("api-gateway", t, "ERROR", "POST /api/orders 504 Gateway Timeout upstream=order-service in 3500ms", 504, 3500, rid, states["api-gateway"], sec + 3.5)

    metrics = pd.DataFrame(metric_rows)
    logs.sort(key=lambda r: r["ts"])

    def at(hhmm: str | None) -> str | None:
        if hhmm is None:
            return None
        h, m = map(int, hhmm.split(":"))
        return (day + timedelta(minutes=hm(h, m))).isoformat().replace("+00:00", "Z")

    truth = [dict(scenario=d["scenario"], type=d["type"], is_incident=d["is_incident"],
                  root_service=d["root_service"], affected_services=d["affected_services"],
                  start_ts=at(d["start"]), failure_ts=at(d["failure"]), end_ts=at(d["end"]),
                  description=d["description"]) for d in INCIDENT_TRUTH]
    return metrics, logs, truth


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--date", default="2026-12-08", help="UTC day to simulate (YYYY-MM-DD)")
    ap.add_argument("--processed", action="store_true", help="also write data/processed/metrics.parquet")
    args = ap.parse_args()

    day = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    metrics, logs, truth = generate(args.seed, day)

    OUT_RAW.mkdir(parents=True, exist_ok=True)
    with open(OUT_RAW / "app_logs.jsonl", "w", encoding="utf-8") as f:
        for r in logs:
            r = dict(r, ts=r["ts"].isoformat(timespec="milliseconds").replace("+00:00", "Z"))
            f.write(json.dumps(r) + "\n")
    m = metrics.copy()
    m["ts"] = m["ts"].map(lambda x: x.isoformat().replace("+00:00", "Z"))
    m.to_csv(OUT_RAW / "metrics.csv", index=False)
    (OUT_RAW / "incident_truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")

    if args.processed:
        OUT_PROCESSED.mkdir(parents=True, exist_ok=True)
        cols = ["ts", "source", "service", "cpu_pct", "mem_pct", "latency_p95_ms", "req_rate", "error_rate"]
        metrics[cols].to_parquet(OUT_PROCESSED / "metrics.parquet", index=False)

    lv = pd.Series([r["level"] for r in logs]).value_counts().to_dict()
    print(f"metrics rows : {len(metrics):,}  ({metrics.service.nunique()} services x {MINUTES} min)")
    print(f"log lines    : {len(logs):,}  levels={lv}")
    print(f"labelled abnormal lines: {sum(r['label'] for r in logs):,}")
    for d in truth:
        print(f"  {d['scenario']} {d['type']:<22} root={d['root_service']:<16} incident={d['is_incident']}  failure={d['failure_ts']}")
    print(f"written to   : {OUT_RAW}")


if __name__ == "__main__":
    main()
