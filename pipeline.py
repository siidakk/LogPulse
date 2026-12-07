"""Orchestrator: runs the agents in order (owner: Codex; Day 1 version added at integration).

    python pipeline.py --day1    # ingest -> windows -> anomalies -> Day 1 report
    python pipeline.py           # full run (Day 2 agents are skipped until they exist)

app/Home.py calls run() from the "Run pipeline" button.
"""
from __future__ import annotations

import importlib
import time
from argparse import ArgumentParser


def _step(name: str, module: str) -> bool:
    """Run module.main(); skip cleanly if the agent isn't written yet."""
    t0 = time.perf_counter()
    try:
        mod = importlib.import_module(module)
    except ImportError as e:
        print(f"[pipeline] {name:<16} SKIPPED ({e})")
        return False
    main = getattr(mod, "main", None)
    if main is None:
        print(f"[pipeline] {name:<16} SKIPPED (no main() yet)")
        return False
    print(f"[pipeline] {name:<16} running...")
    main()
    print(f"[pipeline] {name:<16} done in {time.perf_counter() - t0:.1f}s")
    return True


DAY1 = [
    ("ingest", "agents.ingest"),          # A: raw logs -> events.parquet
    ("features", "common.features"),      # Codex: events + metrics -> windows.parquet
    ("anomaly", "agents.anomaly"),        # A (+ Codex detectors): -> anomalies.json
    ("day1_report", "reports.day1_report"),  # A: -> day1_report.md
]
DAY2 = [
    ("correlate", "agents.correlate"),    # A
    ("predict", "agents.predict"),        # Codex
    ("recommend", "agents.recommend"),    # Codex
]


def run(day1_only: bool = False) -> None:
    for name, module in DAY1 + ([] if day1_only else DAY2):
        _step(name, module)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--day1", action="store_true", help="run only the Day 1 agents")
    run(day1_only=p.parse_args().day1)
