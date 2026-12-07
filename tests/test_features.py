"""C2 feature behavior, fixture parity and module entry point."""

import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from common import io
from common.features import build_windows

START = pd.Timestamp("2026-12-07 09:00", tz="UTC")
KEYS = ["source", "service", "window_start"]


def event(minute: int, level: str = "INFO", template: str = "ok",
          latency: float | None = None, service: str = "api", source: str = "synthetic") -> dict:
    return dict(ts=START + pd.Timedelta(minutes=minute, seconds=8), source=source,
                service=service, level=level, template=template, latency_ms=latency)


def metric(minute: int, cpu: float = 53.0) -> dict:
    return dict(ts=START + pd.Timedelta(minutes=minute), source="synthetic", service="api",
                cpu_pct=cpu, mem_pct=46.0, latency_p95_ms=235.0, req_rate=98.0, error_rate=0.2)


def test_all_fixture_windows():
    events = io.read_events(fixtures=True)
    metrics = io.read_metrics(fixtures=True)
    original = events.copy()
    actual = build_windows(events, metrics)
    expected = io.read_windows(fixtures=True).sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected, check_exact=False, atol=1e-10, rtol=1e-10)
    pd.testing.assert_frame_equal(events, original)


def test_counts_latency_and_empty_minutes():
    events = pd.DataFrame([
        event(2), event(0, "ERROR", "timeout", 10), event(0, "FATAL", "timeout", 30),
        event(0, "WARN", "slow"), event(0, latency=20),
    ])
    windows = build_windows(events)
    assert windows.window_start.tolist() == list(pd.date_range(START, periods=3, freq="min"))
    assert windows.log_count.tolist() == [4, 0, 1]
    assert windows.error_count.tolist() == [2, 0, 0]
    assert windows.warn_count.tolist() == [1, 0, 0]
    assert windows.fatal_count.tolist() == [1, 0, 0]
    assert windows.error_rate.tolist() == [0.5, 0.0, 0.0]
    assert windows.unique_templates.tolist() == [3, 0, 1]
    assert windows.new_templates.tolist() == [3, 0, 0]
    assert windows.latency_mean_ms.iloc[0] == 20
    assert windows.latency_p95_ms.iloc[0] == pytest.approx(29)
    assert windows.latency_p95_ms.iloc[1:].isna().all()
    assert windows[["cpu_pct", "mem_pct", "req_rate"]].isna().all().all()


def test_first_seen_per_source_including_simultaneous_services():
    events = pd.DataFrame([
        event(1, service="db"), event(0), event(0), event(0, service="web"),
        event(1, source="hdfs"), event(1, service="db", template="retry"),
    ])
    windows = build_windows(events).set_index(["source", "service"])
    assert len(windows) == 4
    assert windows.loc[("synthetic", "db"), "new_templates"] == 1
    assert windows.loc[("synthetic", "db"), "unique_templates"] == 2
    assert windows.new_templates.eq(1).all()


def test_metric_alignment_and_precedence():
    events = pd.DataFrame([event(0, "ERROR", latency=50), event(2, latency=80)])
    metrics = pd.DataFrame([metric(0), metric(1), metric(3), {**metric(2), "service": "db"},
                            {**metric(2), "source": "bgl"}])
    windows = build_windows(events, metrics)
    assert len(windows) == 3
    assert windows.error_rate.tolist() == [1, 0, 0]
    assert windows.latency_p95_ms.tolist() == [235, 235, 80]
    assert windows.latency_mean_ms.iloc[0] == 50
    assert windows.cpu_pct.iloc[1] == 53
    assert pd.isna(windows.cpu_pct.iloc[2])
    assert windows.log_count.iloc[1] == 0


def test_rolling_boundaries_separation_and_no_lookahead():
    events = pd.DataFrame([event(i, latency=10 + 2*i) for i in range(35)]
                          + [event(i, service="db", latency=400) for i in range(20)])
    windows = build_windows(events.sample(frac=1, random_state=3))
    api = windows[windows.service == "api"]
    assert api.latency_mean_ms_roll_mean_15.iloc[:14].isna().all()
    assert api.latency_mean_ms_slope_15.iloc[:14].isna().all()
    assert api.latency_mean_ms_roll_mean_15.iloc[14] == 24
    np.testing.assert_allclose(api.latency_mean_ms_slope_15.iloc[14:], 2)
    assert api.latency_mean_ms_z_30.iloc[:9].isna().all()
    assert api.latency_mean_ms_z_30.iloc[9] == pytest.approx(9 / (1.4826 * 5))
    assert api.latency_mean_ms_z_30.iloc[-1] == pytest.approx(29 / (1.4826 * 15))
    assert windows[windows.service == "db"].latency_mean_ms_z_30.isna().all()
    prefix = build_windows(events.iloc[:17])
    pd.testing.assert_frame_equal(api.iloc[:17], prefix)


def test_rolling_missing_metrics_and_mad():
    events = pd.DataFrame([event(i) for i in range(16)])
    metrics = pd.DataFrame([metric(i, i) for i in range(16) if i not in (3, 12)])
    windows = build_windows(events, metrics)
    assert pd.isna(windows.cpu_pct_z_30.iloc[9])
    # The two middle absolute deviations from 5.5 are 2.5 and 3.5.
    assert windows.cpu_pct_z_30.iloc[10] == pytest.approx(4.5 / (1.4826 * 3.0))
    assert pd.isna(windows.cpu_pct_z_30.iloc[12])
    assert windows.cpu_pct_slope_15.isna().all()


def test_custom_frequency_and_empty_input():
    events = pd.DataFrame([event(0), event(1), event(3)])
    metrics = pd.DataFrame([metric(0, 40), metric(1, 60), metric(3, 75)])
    wide = build_windows(events, metrics, freq="2min")
    assert wide.log_count.tolist() == [2, 1]
    assert wide.cpu_pct.tolist() == [50, 75]
    assert len(build_windows(events, metrics, freq="min")) == 4
    empty = build_windows(events.iloc[:0], pd.DataFrame([metric(0)]))
    assert empty.empty
    assert list(empty) == list(io.read_windows(fixtures=True))


def test_duplicate_metric_minute_rejected():
    with pytest.raises(pd.errors.MergeError):
        build_windows(pd.DataFrame([event(0)]), pd.DataFrame([metric(0), metric(0)]))


@pytest.mark.parametrize("with_metrics", [True, False])
def test_module_writes_parquet_in_isolated_project(tmp_path: Path, with_metrics: bool):
    # Use a temporary project so example data never enters data/processed in the checkout.
    package = tmp_path / "common"
    package.mkdir()
    for name in ("__init__.py", "io.py", "schemas.py", "features.py"):
        shutil.copyfile(io.ROOT / "common" / name, package / name)
    processed = tmp_path / "data/processed"
    processed.mkdir(parents=True)
    for name in (["events", "metrics"] if with_metrics else ["events"]):
        shutil.copyfile(io.PATHS["fixtures"] / f"{name}.parquet", processed / f"{name}.parquet")
    subprocess.run([sys.executable, "-m", "common.features"], cwd=tmp_path, check=True)
    actual = pd.read_parquet(processed / "windows.parquet")
    if not with_metrics:
        assert len(actual) == 198
        assert actual[["cpu_pct", "mem_pct", "req_rate"]].isna().all().all()
        assert actual.latency_p95_ms.notna().sum() == 180
        return
    expected = io.read_windows(fixtures=True).sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected, check_exact=False, atol=1e-10, rtol=1e-10)
