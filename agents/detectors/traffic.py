"""C4 traffic-spike classifier: tells NORMAL spikes from REAL problems.

Idea: more traffic alone is not a problem. A spike is "benign" when load goes up
a lot but the health signals stay normal:

    load up    : requests/min > 1.5x the recent normal level
                 (log sources without request metrics: log lines/min > 3x and >= 10)
    healthy    : error rate not up, warnings not up, latency not up, CPU < 90%

"Recent normal" = median of the previous 60 minutes of the same service (the
current minute is excluded, so a spike can't hide inside its own baseline).

Used by agents/anomaly.py: error/volume spikes (and CPU z-score blips) that fall
inside a benign window are dropped, and the benign window is shown in the UI as
"explained: not an incident" (scenario S1).

Run:  python -m agents.detectors.traffic
"""
from __future__ import annotations

import pandas as pd

from common.io import read_windows
from common.schemas import Anomaly, Evidence

BASELINE_MIN = 60          # minutes of history that define "normal"
MIN_HISTORY = 10           # need at least this many minutes before judging
REQ_MULT = 1.5             # requests/min this many times above normal = "load up"
LOG_MULT = 3.0             # log-only sources: log lines/min this many times above normal
MIN_LOG_LINES = 10
ERR_MAX_ABS = 0.05         # error rate may rise to 5% ...
ERR_MULT = 2.0             # ... or 2x normal, whichever is higher, and still be "healthy"
LAT_MULT = 1.5             # latency up to 1.5x normal is still "healthy"
CPU_LIMIT = 90.0
MINUTE = pd.Timedelta(minutes=1)


def _baseline(s: pd.Series) -> pd.Series:
    return s.shift(1).rolling(BASELINE_MIN, min_periods=MIN_HISTORY).median()


def _num(v) -> float | None:
    return None if pd.isna(v) else round(float(v), 3)


def _classify_series(rows: pd.DataFrame) -> list[Anomaly]:
    rows = rows.sort_values("window_start").reset_index(drop=True)
    has_req = rows["req_rate"].notna().any()
    load = rows["req_rate"] if has_req else rows["log_count"].astype(float)
    base_load = _baseline(load)
    if has_req:
        load_up = (base_load > 0) & (load > REQ_MULT * base_load)
    else:
        load_up = (load >= MIN_LOG_LINES) & (load > LOG_MULT * base_load.clip(lower=1))

    base_err = _baseline(rows["error_rate"]).fillna(0)
    err_ok = rows["error_rate"] <= (ERR_MULT * base_err).clip(lower=ERR_MAX_ABS)
    base_warn = _baseline(rows["warn_count"].astype(float)).fillna(0)
    warn_ok = rows["warn_count"] <= (ERR_MULT * base_warn).clip(lower=1)
    base_lat = _baseline(rows["latency_p95_ms"])
    lat_ok = rows["latency_p95_ms"].isna() | base_lat.isna() | (rows["latency_p95_ms"] <= LAT_MULT * base_lat)
    cpu_ok = rows["cpu_pct"].isna() | (rows["cpu_pct"] < CPU_LIMIT)

    benign = load_up & err_ok & warn_ok & lat_ok & cpu_ok
    out = []
    for i in rows.index[benign.fillna(False)]:
        r = rows.loc[i]
        start = r["window_start"]
        ratio = float(load[i] / max(base_load[i], 1e-9))
        out.append(Anomaly(
            id=f"traffic:{r['source']}:{r['service']}:{start.isoformat()}",
            source=r["source"], service=r["service"], ts_start=start, ts_end=start + MINUTE,
            type="benign_traffic_spike", severity="low",
            score=round(min(1.0, ratio / 5), 3), detector="traffic", lead_time_min=None,
            evidence=Evidence(log_samples=[], window=f"{start.isoformat()}/{(start + MINUTE).isoformat()}",
                              metrics={
                                  "load": _num(load[i]), "load_baseline": _num(base_load[i]),
                                  "load_ratio": round(ratio, 2),
                                  "error_rate": _num(r["error_rate"]), "error_rate_baseline": _num(base_err[i]),
                                  "latency_p95_ms": _num(r["latency_p95_ms"]),
                                  "latency_baseline_ms": _num(base_lat[i]),
                                  "cpu_pct": _num(r["cpu_pct"]),
                              }),
        ))
    return out


def classify(windows: pd.DataFrame) -> list[Anomaly]:
    """Return one benign_traffic_spike per minute where load is up but health is normal."""
    out: list[Anomaly] = []
    for _, rows in windows.groupby(["source", "service"], observed=True):
        out.extend(_classify_series(rows))
    return sorted(out, key=lambda a: (a.ts_start, a.id))


if __name__ == "__main__":
    from collections import Counter

    found = classify(read_windows())
    print(f"{len(found)} benign traffic minutes", dict(Counter((a.source, a.service) for a in found)))
