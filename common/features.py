"""Build the per-source, per-service feature table used by LogSentinel."""

import numpy as np
import pandas as pd

from common import io

SERIES = ["source", "service"]
KEYS = [*SERIES, "window_start"]
COUNTS = ["log_count", "error_count", "warn_count", "fatal_count",
          "unique_templates", "new_templates"]
METRICS = ["cpu_pct", "mem_pct", "req_rate"]
FEATURES = [*COUNTS[:4], "error_rate", *COUNTS[4:], "latency_mean_ms",
            "latency_p95_ms", *METRICS]
SUFFIXES = ["roll_mean_15", "slope_15", "z_30"]
COLUMNS = KEYS + FEATURES + [f"{f}_{s}" for f in FEATURES for s in SUFFIXES]


def _aggregate(events: pd.DataFrame, freq: str) -> pd.DataFrame:
    """Count distinct templates in each bucket and in their first source bucket."""
    logs = events.copy()
    logs["window_start"] = pd.to_datetime(logs["ts"], utc=True).dt.floor(freq)
    first = logs.groupby(["source", "template"], observed=True)["window_start"].transform("min")
    logs["new"] = logs["template"].where(logs["window_start"].eq(first))
    logs["error"] = logs["level"].isin(["ERROR", "FATAL"])
    logs["warning"] = logs["level"].eq("WARN")
    logs["fatal"] = logs["level"].eq("FATAL")
    logs["latency_ms"] = pd.to_numeric(logs["latency_ms"]).astype(float)
    groups = logs.groupby(KEYS, observed=True)
    counts = groups.agg(
        log_count=("level", "size"),
        error_count=("error", "sum"),
        warn_count=("warning", "sum"),
        fatal_count=("fatal", "sum"),
        unique_templates=("template", "nunique"),
        new_templates=("new", "nunique"),
        latency_mean_ms=("latency_ms", "mean"),
    )
    counts["latency_p95_ms"] = groups["latency_ms"].quantile(0.95)
    return counts.reset_index()


def _fill_gaps(counts: pd.DataFrame, freq: str) -> pd.DataFrame:
    """Only expand the observed time span of each individual service."""
    parts = []
    for (source, service), rows in counts.groupby(SERIES, observed=True):
        times = rows["window_start"]
        index = pd.date_range(times.min(), times.max(), freq=freq, name="window_start")
        part = rows.set_index("window_start").reindex(index)
        part["source"], part["service"] = source, service
        parts.append(part.reset_index())
    windows = pd.concat(parts, ignore_index=True)
    windows[COUNTS] = windows[COUNTS].fillna(0).astype("int64")
    windows["error_rate"] = windows["error_count"] / windows["log_count"].clip(lower=1)
    return windows


def _join_metrics(windows: pd.DataFrame, metrics: pd.DataFrame | None, freq: str) -> pd.DataFrame:
    if metrics is None or metrics.empty:
        windows[METRICS] = np.nan
        return windows

    # Keep the log-derived error fraction and use measured p95 where available.
    measurements = metrics[SERIES + METRICS + ["latency_p95_ms"]].copy()
    measurements["window_start"] = pd.to_datetime(metrics["ts"], utc=True).dt.floor(freq)
    if pd.tseries.frequencies.to_offset(freq) > pd.offsets.Minute():
        measurements = measurements.groupby(KEYS, as_index=False, observed=True).mean()
    joined = windows.merge(measurements, on=KEYS, how="left", validate="one_to_one",
                           suffixes=("", "_metric"))
    joined["latency_p95_ms"] = joined.pop("latency_p95_ms_metric").fillna(joined["latency_p95_ms"])
    return joined


def _robust_z(series: pd.Series) -> np.ndarray:
    """Use each trailing window's own median, ignoring missing measurements."""
    values = series.to_numpy(dtype=float, na_value=np.nan)
    scores = np.full(len(values), np.nan)
    history = series.rolling(30, min_periods=10)
    # Constant windows have zero MAD. Skip them cheaply on sparse Loghub timelines.
    eligible = (history.max() > history.min()) & series.notna()
    indices = np.flatnonzero(eligible)
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(values, (29, 0),
                                                              constant_values=np.nan), 30)
    # Bound the memory needed for the median and absolute-deviation arrays.
    for start in range(0, len(indices), 8192):
        end = indices[start:start + 8192]
        sample = windows[end]
        median = np.nanmedian(sample, axis=1)
        mad = np.nanmedian(np.abs(sample - median[:, None]), axis=1)
        valid = mad > 0
        scores[end[valid]] = (values[end[valid]] - median[valid]) / (1.4826 * mad[valid])
    return scores


def _rolling(rows: pd.DataFrame) -> pd.DataFrame:
    # For x = 0..14, centering x makes the fitted intercept drop out of the slope.
    x = np.arange(15) - 7
    derived = {}
    for name in FEATURES:
        series = rows[name]
        values = series.to_numpy(dtype=float, na_value=np.nan)
        slope = np.full(len(rows), np.nan)
        if len(rows) >= 15:
            history = np.lib.stride_tricks.sliding_window_view(values, 15)
            slope[14:] = (history @ x) / (x @ x)
        derived[f"{name}_roll_mean_15"] = series.rolling(15).mean()
        derived[f"{name}_slope_15"] = slope
        derived[f"{name}_z_30"] = _robust_z(series)
    return pd.concat([rows, pd.DataFrame(derived, index=rows.index)], axis=1)


def build_windows(events: pd.DataFrame, metrics: pd.DataFrame | None = None,
                  freq: str = "1min") -> pd.DataFrame:
    """Build UTC windows from logs, including quiet minutes between observed events.

    Higher-frequency metric samples in a wider bucket are averaged. Slopes are
    expressed per bucket. A zero MAD or insufficient history leaves a missing score.
    """
    if events.empty:
        return pd.DataFrame(columns=COLUMNS)
    windows = _fill_gaps(_aggregate(events, freq), freq)
    windows = _join_metrics(windows, metrics, freq)
    parts = [_rolling(rows) for _, rows in windows.groupby(SERIES, observed=True)]
    return pd.concat(parts, ignore_index=True)[COLUMNS]


def main() -> None:
    if not io.PATHS["events"].is_file():
        raise SystemExit(f"Missing input: {io.PATHS['events']}. Run ingestion first.")
    metrics = io.read_metrics() if io.PATHS["metrics"].is_file() else None
    windows = build_windows(io.read_events(), metrics)
    path = io.PATHS["windows"]
    path.parent.mkdir(parents=True, exist_ok=True)
    windows.to_parquet(path, index=False)
    print(f"Wrote {len(windows):,} windows to {path}")


if __name__ == "__main__":
    main()
