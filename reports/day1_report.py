"""Day 1 validation + report generator (owner: A)

- Window-level precision / recall against known labels (BGL labels, synthetic truth)
- Lead time for synthetic scenarios
- Writes outputs/day1_report.md

Run:  python -m reports.day1_report
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from reports import eda

ROOT = Path(__file__).resolve().parents[1]
EVENTS = ROOT / "data" / "processed" / "events.parquet"
WINDOWS = ROOT / "data" / "processed" / "windows.parquet"
ANOMS = ROOT / "outputs" / "anomalies.json"
OUT = ROOT / "outputs" / "day1_report.md"

SEV_RANK = {"high": 0, "med": 1, "low": 2}


def flagged_windows(windows: pd.DataFrame, anoms: pd.DataFrame) -> pd.Series:
    """True for each window covered by at least one (non-benign) anomaly."""
    flag = pd.Series(False, index=windows.index)
    a = anoms[anoms["type"] != "benign_traffic_spike"]
    for r in a.itertuples():
        m = ((windows["source"] == r.source) & (windows["service"] == r.service)
             & (windows["window_start"] >= r.ts_start) & (windows["window_start"] < r.ts_end))
        flag |= m
    return flag


def precision_recall(events: pd.DataFrame, windows: pd.DataFrame, anoms: pd.DataFrame) -> pd.DataFrame:
    """A window is truly bad if any line in it has label = 1.
    Precision = of flagged windows, how many were truly bad.
    Recall    = of truly bad windows, how many we flagged."""
    lab = events.dropna(subset=["label"]).assign(window_start=lambda d: d["ts"].dt.floor("min"))
    if lab.empty:
        return pd.DataFrame()
    truth = (lab.groupby(["source", "service", "window_start"])["label"].max()
                .rename("truth").reset_index())
    w = windows.merge(truth, on=["source", "service", "window_start"], how="inner")
    # Score all anomalies, then each detector alone, so we can see which one is precise.
    subsets = {"all detectors": anoms}
    for d in sorted(anoms["detector"].unique()):
        subsets[f"{d} only"] = anoms[anoms["detector"] == d]
    rows = []
    for name, subset in subsets.items():
        pred = flagged_windows(w, subset).astype(int)
        for source, g in w.assign(pred=pred).groupby("source"):
            tp = int(((g.pred == 1) & (g.truth == 1)).sum())
            fp = int(((g.pred == 1) & (g.truth == 0)).sum())
            fn = int(((g.pred == 0) & (g.truth == 1)).sum())
            p = tp / (tp + fp) if tp + fp else 0.0
            r = tp / (tp + fn) if tp + fn else 0.0
            f1 = 2 * p * r / (p + r) if p + r else 0.0
            rows.append({"source": source, "detectors": name, "windows": len(g),
                         "bad_windows": int(g.truth.sum()), "TP": tp, "FP": fp, "FN": fn,
                         "precision": round(p, 3), "recall": round(r, 3), "f1": round(f1, 3)})
    return pd.DataFrame(rows)


def md_table(df: pd.DataFrame) -> str:
    if df.empty:
        return "_none_\n"
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        lines.append("| " + " | ".join(str(v).replace("|", "\\|").replace("\n", " ") for v in r) + " |")
    return "\n".join(lines) + "\n"


def why(a: dict) -> str:
    d = a["evidence"]["metrics"]
    if a["detector"] == "threshold" and "limit" in d:
        return f"error rate {d.get('error_rate')} > limit {d.get('limit')}"
    if a["detector"] == "zscore" and d.get("z") is not None:
        return f"z = {d.get('z')}"
    if a["detector"] == "iforest":
        feats = [k.split(".", 1)[1] for k in d if k.startswith("top_deviating_features.")]
        return "unusual mix of " + ", ".join(feats)
    if a["detector"] == "template":
        return f"new/rare message type ({int(d.get('occurrences') or 0)}x)"
    if a["detector"] == "trend":
        return f"steadily rising (slope {d.get('slope')}/min)"
    return f"{a['type']} ({a['detector']})"


def build_report() -> str:
    events = pd.read_parquet(EVENTS)
    windows = pd.read_parquet(WINDOWS)
    windows["window_start"] = pd.to_datetime(windows["window_start"], utc=True)
    raw = json.loads(ANOMS.read_text())
    anoms = pd.DataFrame(raw)
    anoms["ts_start"] = pd.to_datetime(anoms["ts_start"], utc=True)
    anoms["ts_end"] = pd.to_datetime(anoms["ts_end"], utc=True)

    summary = eda.source_summary(events)
    summary["start"] = summary["start"].dt.strftime("%Y-%m-%d %H:%M")
    summary["end"] = summary["end"].dt.strftime("%Y-%m-%d %H:%M")
    pr = precision_recall(events, windows, anoms)

    ranked = sorted([a for a in raw if a["type"] != "benign_traffic_spike"],
                    key=lambda a: (SEV_RANK[a["severity"]], -a["score"]))
    # At most 2 per (source, service, type), so the top 10 isn't one error repeated.
    seen: dict[tuple, int] = {}
    real = []
    for a in ranked:
        k = (a["source"], a["service"], a["type"])
        if seen.get(k, 0) < 2:
            seen[k] = seen.get(k, 0) + 1
            real.append(a)
    top = pd.DataFrame([{
        "id": a["id"], "source": a["source"], "service": a["service"],
        "time (UTC)": a["ts_start"][:16].replace("T", " "), "type": a["type"],
        "severity": a["severity"], "why": why(a),
        "evidence": (a["evidence"]["log_samples"][0][:110] if a["evidence"]["log_samples"] else ""),
    } for a in real[:10]])

    affected = (anoms[anoms["type"] != "benign_traffic_spike"]
                .groupby(["source", "service"])
                .agg(anomalies=("id", "size"), high=("severity", lambda x: int((x == "high").sum())),
                     types=("type", lambda x: ", ".join(sorted(x.unique()))))
                .reset_index().sort_values(["high", "anomalies"], ascending=False))
    by_type = pd.crosstab(anoms["source"], anoms["type"]).reset_index()
    lead = anoms.dropna(subset=["lead_time_min"]) if "lead_time_min" in anoms else pd.DataFrame()

    patterns = []
    for s in summary.itertuples():
        tt = eda.top_templates(events, s.source, n=1)
        et = eda.top_templates(events, s.source, n=1, errors_only=True)
        line = (f"- **{s.source}**: {s.lines:,} lines, {s.templates} message types; "
                f"{s.error_pct}% ERROR/FATAL. Most common: `{tt.iloc[0]['template'][:80]}` "
                f"({tt.iloc[0]['share_pct']}%).")
        if not et.empty:
            line += f" Most common warning/error: `{et.iloc[0]['template'][:80]}` ({int(et.iloc[0]['count'])}x)."
        patterns.append(line)

    parts = [
        "# LogSentinel: Day 1 Report\n",
        "_Generated by `reports/day1_report.py`._\n",
        "## 1. Sources and formats\n", md_table(summary),
        "\n## 2. Key patterns found\n", "\n".join(patterns) + "\n",
        "\n## 3. Anomalies by source and type\n", md_table(by_type),
        "\n## 4. Top 10 anomalies\n", md_table(top),
        "\n## 5. Affected services\n", md_table(affected),
        "\n## 6. Validation against known labels (window level)\n",
        md_table(pr) if not pr.empty else "_No labelled data available yet._\n",
        "\n_A window is a 1-minute bucket per service. Precision = share of flagged windows that were "
        "truly bad. Recall = share of truly bad windows we flagged._\n",
        "\n## 7. Early warning signals (lead time before known failures)\n",
        md_table(lead[["id", "service", "type", "lead_time_min"]]) if not lead.empty
        else "_Available once the synthetic set with `incident_truth.json` is ingested._\n",
        "\n## 8. Handoff to Day 2\n",
        "- `outputs/anomalies.json` → **Correlation agent** groups these into incidents and finds the root service.\n"
        "- `data/processed/windows.parquet` → **Prediction agent** trains on the rolling features "
        "(`*_slope_15`, `*_z_30`).\n"
        "- `data/processed/events.parquet` → **Advisor agent** searches log lines as evidence.\n",
    ]
    return "\n".join(parts)


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build_report(), encoding="utf-8")
    print(f"[report] wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
