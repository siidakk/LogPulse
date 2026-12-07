"""Repository-relative paths and file access for agents and dashboard pages."""

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import TypeAdapter

from common.schemas import Model

ROOT = Path(__file__).resolve().parents[1]
PATHS = {
    "root": ROOT,
    "raw": ROOT / "data/raw",
    "processed": ROOT / "data/processed",
    "outputs": ROOT / "outputs",
    "fixtures": ROOT / "tests/fixtures",
    "config": ROOT / "config",
}
for name in ("events", "metrics", "windows"):
    PATHS[name] = PATHS["processed"] / f"{name}.parquet"
for name in ("anomalies", "incidents", "predictions", "recommendations"):
    PATHS[name] = PATHS["outputs"] / f"{name}.json"
PATHS["day1_report"] = PATHS["outputs"] / "day1_report.md"


def _table(name: str, fixtures: bool) -> pd.DataFrame:
    directory = PATHS["fixtures" if fixtures else "processed"]
    return pd.read_parquet(directory / f"{name}.parquet")


def read_events(fixtures: bool = False) -> pd.DataFrame:
    return _table("events", fixtures)


def read_metrics(fixtures: bool = False) -> pd.DataFrame:
    return _table("metrics", fixtures)


def read_windows(fixtures: bool = False) -> pd.DataFrame:
    return _table("windows", fixtures)


def _json_path(name: str, fixtures: bool) -> Path:
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError("Expected a JSON filename without directories")
    return PATHS["fixtures" if fixtures else "outputs"] / (name.removesuffix(".json") + ".json")


def read_json(name: str, fixtures: bool = False) -> Any:
    """Return ordinary Python values for use by Streamlit and agents."""
    return json.loads(_json_path(name, fixtures).read_text(encoding="utf-8"))


def write_json(name: str, items: Iterable[Model | dict[str, Any]], model: type[Model]) -> None:
    """Validate the entire batch before replacing an existing result."""
    path = _json_path(name, False)
    adapter = TypeAdapter(list[model])
    rows = adapter.validate_python(list(items))
    payload = adapter.dump_json(rows, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload + b"\n")


if __name__ == "__main__":
    for reader in (read_events, read_metrics, read_windows):
        print(f"{reader.__name__}: {len(reader(fixtures=True))} fixture rows")
