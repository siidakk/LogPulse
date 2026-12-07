"""C1 contract and cross-file checks. No generated production files required."""

from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from common import io
from common.schemas import MODELS, Anomaly, Incident, Prediction, validate_file

FIXTURES = io.PATHS["fixtures"]
KEYS = ["source", "service"]
METRICS = ["cpu_pct", "mem_pct", "latency_p95_ms", "req_rate", "error_rate"]
COUNTS = ["log_count", "error_count", "warn_count", "fatal_count",
          "unique_templates", "new_templates"]


@pytest.mark.parametrize("name,model", MODELS.items())
def test_json_contract(name, model):
    rows = validate_file(FIXTURES / f"{name}.json", model)
    assert rows
    assert [row.model_dump(mode="json") for row in rows] == io.read_json(name, fixtures=True)


def test_event_contract():
    events = io.read_events(fixtures=True)
    assert list(events) == [
        "ts", "source", "service", "host", "level", "event_id", "template",
        "message", "error_code", "entity_id", "latency_ms", "label",
    ]
    assert 180 <= len(events) <= 220
    assert str(events.ts.dt.tz) == "UTC"
    assert set(events.source) == {"hdfs", "bgl", "openstack", "synthetic"}
    assert events.level.isin(["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]).all()
    assert events.label.dropna().isin([0, 1]).all()
    assert events.iloc[:, :8].notna().all().all()
    assert events.groupby("source").ts.apply(lambda t: t.dt.year.nunique()).eq(1).all()


def test_minute_tables():
    metrics = io.read_metrics(fixtures=True)
    windows = io.read_windows(fixtures=True)
    assert list(metrics) == ["ts", *KEYS, *METRICS]
    assert metrics.service.nunique() == 5
    assert metrics[["cpu_pct", "mem_pct"]].apply(lambda x: x.between(0, 100)).all().all()
    assert metrics.error_rate.between(0, 1).all()
    assert (metrics[["req_rate", "latency_p95_ms"]] >= 0).all().all()
    for table, time in [(metrics, "ts"), (windows, "window_start")]:
        assert str(table[time].dt.tz) == "UTC"
        assert table[time].eq(table[time].dt.floor("min")).all()
        assert not table.duplicated(KEYS + [time]).any()
        gaps = table.groupby(KEYS)[time].diff().dropna()
        assert gaps.eq(pd.Timedelta(minutes=1)).all()
    assert (windows[COUNTS] >= 0).all().all()
    assert windows.error_rate.between(0, 1).all()
    for column in COUNTS + METRICS:
        for suffix in ("roll_mean_15", "slope_15", "z_30"):
            assert f"{column}_{suffix}" in windows
    assert windows.mem_pct_slope_15.notna().any()
    assert windows.req_rate_z_30.notna().any()
    indexed = windows.set_index(KEYS + ["window_start"])
    expected = metrics.rename(columns={"ts": "window_start"}).set_index(indexed.index.names)
    pd.testing.assert_frame_equal(indexed.loc[expected.index, METRICS], expected)
    assert windows.loc[windows.source != "synthetic", "cpu_pct"].isna().all()
    events = io.read_events(fixtures=True)
    events["window_start"] = events.ts.dt.floor("min")
    groups = events.groupby(KEYS + ["window_start"])
    assert indexed.log_count.sort_index().equals(groups.size())
    errors = groups["level"].apply(lambda s: s.isin(["ERROR", "FATAL"]).sum())
    assert indexed.error_count.sort_index().equals(errors)


def test_scenario_evidence_and_report():
    events = io.read_events(fixtures=True)
    anomalies = validate_file(FIXTURES / "anomalies.json", Anomaly)
    by_id = {a.id: a for a in anomalies}
    assert len(by_id) == len(anomalies)
    incident, = validate_file(FIXTURES / "incidents.json", Incident)
    assert incident.root_service == "postgres-db"
    assert [item.ref for item in incident.timeline] == incident.anomaly_ids
    assert [item.ts for item in incident.timeline] == sorted(item.ts for item in incident.timeline)
    for item in incident.timeline:
        anomaly = by_id[item.ref]
        assert (item.ts, item.service) == (anomaly.ts_start, anomaly.service)
        assert incident.ts_start <= item.ts < incident.ts_end
    nodes = {node.id for node in incident.graph.nodes}
    assert nodes == set(incident.affected_services)
    assert any(edge.src == incident.root_service for edge in incident.graph.edges)
    for edge in incident.graph.edges:
        assert {edge.src, edge.dst} <= nodes
    report = (FIXTURES / "day1_report.md").read_text(encoding="utf-8")
    assert report.startswith("# Day 1") and incident.incident_id in report
    for a in anomalies:
        matches = events.loc[
            events.ts.between(a.ts_start, a.ts_end, inclusive="left")
            & (events.service == a.service) & (events.source == a.source)
        ]
        assert a.evidence.log_samples and set(a.evidence.log_samples) <= set(matches.message)
        assert a.id in report and a.service in report
    actions = io.read_json("recommendations", fixtures=True)
    for action in actions:
        assert set(action["evidence_refs"]) <= set(by_id) | {incident.incident_id}
    assert min(actions, key=lambda r: r["priority"])["target"] == incident.root_service


def test_prediction_factors_match_windows():
    windows = io.read_windows(fixtures=True).set_index(KEYS + ["window_start"])
    for row in validate_file(FIXTURES / "predictions.json", Prediction):
        window = windows.loc[(row.source, row.service, row.as_of)]
        assert len(row.top_factors) == 3
        for factor in row.top_factors:
            assert factor.value == pytest.approx(window[factor.feature])


@pytest.mark.parametrize("field,value", [
    ("risk_score", 1.01), ("risk_level", "Critical"), ("unexpected", 0),
    ("top_factors", [{"feature": "cpu_pct"}]),
])
def test_invalid_prediction(field, value):
    row = io.read_json("predictions", fixtures=True)[0]
    with pytest.raises(ValidationError):
        Prediction.model_validate({**row, field: value})


def test_write_roundtrip_and_invalid_batch(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(io.PATHS, "outputs", tmp_path / "outputs")
    rows = io.read_json("anomalies.json", fixtures=True)
    io.write_json("anomalies", [Anomaly.model_validate(rows[0]), *rows[1:]], Anomaly)
    assert io.read_json("anomalies.json") == rows
    with pytest.raises(ValidationError):
        io.write_json("anomalies", [rows[0], {**rows[1], "severity": "critical"}], Anomaly)
    assert io.read_json("anomalies") == rows
    with pytest.raises(ValueError):
        io.write_json("../outside", rows, Anomaly)


def test_no_implicit_fixture_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.setitem(io.PATHS, "processed", tmp_path)
    monkeypatch.setitem(io.PATHS, "outputs", tmp_path)
    for reader in (io.read_events, io.read_metrics, io.read_windows):
        with pytest.raises(FileNotFoundError):
            reader()
    with pytest.raises(FileNotFoundError):
        io.read_json("incidents")
