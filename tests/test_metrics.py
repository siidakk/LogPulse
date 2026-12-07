"""Metric detector checks with isolated synthetic truth."""

import json

import pandas as pd
import pytest

from agents.detectors.metrics import detect
from common.io import PATHS, read_windows
from common.schemas import Anomaly


@pytest.fixture
def windows(tmp_path, monkeypatch):
    monkeypatch.setitem(PATHS, "raw", tmp_path)
    (tmp_path / "synthetic").mkdir()
    return read_windows(fixtures=True)


def test_s2_s4_before_failure(windows):
    truth = [
        {"service": "order-service", "failure_ts": "2026-12-07T09:34:00Z", "is_incident": True},
        {"service": "payment-service", "failure_ts": "2026-12-07T09:32:00Z", "is_incident": True},
        {"service": "payment-service", "failure_ts": "2026-12-07T09:21:00Z", "is_incident": False},
    ]
    (PATHS["raw"] / "synthetic/incident_truth.json").write_text(json.dumps(truth))
    before = windows.copy()
    signals = detect(windows)
    pd.testing.assert_frame_equal(windows, before)
    assert signals == detect(windows.sample(frac=1, random_state=42))
    assert len({a.id for a in signals}) == len(signals)
    for service, kind, lead in [("order-service", "resource_trend", 11),
                                ("payment-service", "latency_spike", 12)]:
        first = next(a for a in signals if a.service == service and a.type == kind)
        assert first.lead_time_min == lead
        assert first.ts_end - first.ts_start == pd.Timedelta(minutes=1)
        assert {"baseline", "z", "slope"} <= first.evidence.metrics.keys()
        assert Anomaly.model_validate_json(first.model_dump_json()) == first


@pytest.mark.parametrize("metric,kind", [("cpu_pct", "cpu_high"), ("mem_pct", "mem_high"),
                                          ("latency_p95_ms", "latency_spike")])
def test_strict_limits_and_negative_z(windows, metric, kind):
    rows = windows[windows.service == "auth-service"].iloc[:4].copy()
    limit = 120 if metric == "latency_p95_ms" else 90
    rows[metric] = [40, 40, limit, limit + 1]
    rows[metric + "_z_30"] = [0, -3.1, 3, 4]
    found = [a for a in detect(rows) if a.type == kind]
    assert [(a.ts_start.minute, a.detector) for a in found] == [
        (1, "zscore"), (3, "threshold"), (3, "zscore")]
    assert all(a.lead_time_min is None for a in found)
    assert found[-1].evidence.metrics["baseline"] == 40


@pytest.mark.parametrize("metric,limit", [("cpu_pct", 1.0), ("mem_pct", 0.5)])
def test_ten_consecutive_minutes(windows, metric, limit):
    rows = windows[windows.service == "auth-service"].iloc[:11].copy()
    rows[metric + "_slope_15"] = [limit] + [limit + 0.01] * 10
    assert [a.ts_start.minute for a in detect(rows) if a.detector == "trend"] == [10]
    assert not detect(rows.drop(rows.index[5]))
    rows.loc[rows.index[5], metric] = float("nan")
    assert not detect(rows)


def test_no_cross_service_or_source_streak(windows):
    rows = windows[windows.service == "auth-service"].iloc[:15].copy()
    rows["cpu_pct_slope_15"] = 2.0
    rows.loc[rows.index[5:10], "source"] = "bgl"
    rows.loc[rows.index[10:], "service"] = "db"
    assert not detect(rows)
    assert not detect(windows.iloc[:0])
