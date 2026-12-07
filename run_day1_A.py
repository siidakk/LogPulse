"""Runs A's Day 1 chain in order (until Codex's pipeline.py --day1 exists).

    python run_day1_A.py
"""
from agents import anomaly, ingest
from common import features
from reports import day1_report

if __name__ == "__main__":
    ingest.main()          # Agent 1: raw logs   -> data/processed/events.parquet
    features.main()        # (Codex stand-in)    -> data/processed/windows.parquet
    anomaly.main()         # Agent 2: detectors  -> outputs/anomalies.json
    day1_report.main()     # validation + report -> outputs/day1_report.md
