"""Agent 1: Ingestion / Parser  (owner: A)

Reads raw logs from every source, cuts each line into fields, cleans them,
mines templates, and writes ONE table: data/processed/events.parquet

Run:  python -m agents.ingest
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "processed" / "events.parquet"

EVENT_COLUMNS = [
    "ts", "source", "service", "host", "level", "event_id", "template",
    "message", "error_code", "entity_id", "latency_ms", "label",
]

# ---------------------------------------------------------------------------
# 1. One regex per source. Each turns a raw text line into named parts.
# ---------------------------------------------------------------------------
# HDFS:  081109 203615 148 INFO dfs.DataNode$PacketResponder: <message>
RE_HDFS = re.compile(r"^(?P<date>\d{6}) (?P<time>\d{6}) (?P<pid>\d+) (?P<level>\w+) (?P<component>[^:]+): (?P<msg>.*)$")

# BGL:   <label> <epoch> <date> <node> <time> <node> <type> <component> <level> <message>
RE_BGL = re.compile(
    r"^(?P<label>\S+) (?P<epoch>\d+) (?P<date>\S+) (?P<node>\S+) (?P<time>\S+) (?P<node2>\S+) "
    r"(?P<type>\S+) (?P<component>\S+) (?P<level>\S+) (?P<msg>.*)$"
)

# OpenStack: nova-api.log.1.2017-05-16_13:53:08 2017-05-16 00:00:00.008 25746 INFO nova.x.y [req-...] <message>
RE_OPENSTACK = re.compile(
    r"^(?P<file>[\w-]+)\.log\S*\s+(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+) (?P<pid>\d+) "
    r"(?P<level>\w+) (?P<component>\S+) (?:\[(?P<ctx>[^\]]*)\] )?(?P<msg>.*)$"
)

# Field extractors used on the message text
RE_BLOCK = re.compile(r"blk_-?\d+")
RE_INSTANCE = re.compile(r"\[instance: ([0-9a-f-]{36})\]")
RE_REQ = re.compile(r"req-[0-9a-f-]{36}")
RE_STATUS = re.compile(r"status: (\d{3})")
RE_TIME = re.compile(r"time: ([\d.]+)")
RE_EXCEPTION = re.compile(r"\b([A-Z]\w*(?:Exception|Error))\b")
RE_ERRNO = re.compile(r"errno[ =:]*(\d+)", re.I)
RE_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# Level names differ between systems. Map them all onto one scale.
LEVEL_MAP = {
    "WARNING": "WARN", "WARN": "WARN",
    "SEVERE": "ERROR", "FAILURE": "ERROR", "ERR": "ERROR", "ERROR": "ERROR",
    "CRITICAL": "FATAL", "FATAL": "FATAL",
    "INFO": "INFO", "DEBUG": "DEBUG", "TRACE": "DEBUG",
}


def norm_level(level: str) -> str:
    return LEVEL_MAP.get(str(level).upper(), "INFO")


def extract_error_code(msg: str) -> Optional[str]:
    """HTTP status >= 400, else an exception class name, else an errno."""
    m = RE_STATUS.search(msg)
    if m and int(m.group(1)) >= 400:
        return f"HTTP_{m.group(1)}"
    m = RE_EXCEPTION.search(msg)
    if m:
        return m.group(1)
    m = RE_ERRNO.search(msg)
    if m:
        return f"ERRNO_{m.group(1)}"
    return None


# ---------------------------------------------------------------------------
# 2. Per-source parsers. Each returns a dict (one row) or None if no match.
# ---------------------------------------------------------------------------
def parse_hdfs(line: str) -> Optional[dict]:
    m = RE_HDFS.match(line)
    if not m:
        return None
    comp = m["component"]
    # NameNode-side classes vs DataNode-side classes
    # Names match config/services.yaml (B): dfs.NameNode / dfs.DataNode
    service = "dfs.NameNode" if any(k in comp for k in ("FSNamesystem", "NameNode", "StateChange")) else "dfs.DataNode"
    blk = RE_BLOCK.search(m["msg"])
    return {
        "ts": pd.to_datetime(m["date"] + m["time"], format="%y%m%d%H%M%S", utc=True),
        "service": service, "host": f"pid-{m['pid']}", "level": norm_level(m["level"]),
        "message": m["msg"], "entity_id": blk.group(0) if blk else None,
        "latency_ms": None, "label": None,
    }


def parse_bgl(line: str) -> Optional[dict]:
    m = RE_BGL.match(line)
    if not m:
        return None
    return {
        "ts": pd.to_datetime(m["time"], format="%Y-%m-%d-%H.%M.%S.%f", utc=True),
        "service": f"{m['type']} {m['component']}",     # e.g. "RAS KERNEL"
        "host": m["node"], "level": norm_level(m["level"]),
        "message": m["msg"], "entity_id": m["node"],
        "latency_ms": None,
        "label": 0 if m["label"] == "-" else 1,          # "-" = normal, anything else = alert
    }


def parse_openstack(line: str) -> Optional[dict]:
    m = RE_OPENSTACK.match(line)
    if not m:
        return None
    msg = m["msg"]
    t = RE_TIME.search(msg)
    inst = RE_INSTANCE.search(msg)
    req = RE_REQ.search(m["ctx"] or "")
    return {
        "ts": pd.to_datetime(m["ts"], format="%Y-%m-%d %H:%M:%S.%f", utc=True),
        "service": m["file"],                            # nova-api / nova-compute / nova-scheduler
        "host": f"pid-{m['pid']}", "level": norm_level(m["level"]),
        "message": msg,
        "entity_id": inst.group(1) if inst else (req.group(0) if req else None),
        "latency_ms": float(t.group(1)) * 1000 if t else None,
        "label": None,
    }


def parse_synthetic_record(rec: dict) -> Optional[dict]:
    """B's synthetic JSONL. Field names are read flexibly until B confirms them."""
    ts = rec.get("ts") or rec.get("timestamp") or rec.get("time")
    if ts is None:
        return None
    return {
        "ts": pd.to_datetime(ts, utc=True),
        "service": rec.get("service", "unknown"),
        "host": rec.get("host", "unknown"),
        "level": norm_level(rec.get("level", "INFO")),
        "message": str(rec.get("message") or rec.get("msg") or ""),
        "entity_id": rec.get("entity_id") or rec.get("trace_id") or rec.get("request_id"),
        "latency_ms": rec.get("latency_ms"),
        "label": rec.get("label"),
        "error_code": rec.get("error_code") or (
            f"HTTP_{int(rec['status'])}" if rec.get("status") and int(rec["status"]) >= 400 else None),
    }


PARSERS: dict[str, tuple[str, Callable[[str], Optional[dict]]]] = {
    "hdfs": ("loghub/hdfs/*.log", parse_hdfs),
    "bgl": ("loghub/bgl/*.log", parse_bgl),
    "openstack": ("loghub/openstack/*.log", parse_openstack),
}


# ---------------------------------------------------------------------------
# 3. Template mining: turn "Received block blk_123 of size 67108864"
#    into "Received block <*> of size <*>" and give it an id.
# ---------------------------------------------------------------------------
MASKS = [
    (re.compile(r"blk_-?\d+"), "<BLK>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "<UUID>"),
    (re.compile(r"req-<UUID>"), "<REQ>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<IP>"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<HEX>"),
    (re.compile(r"\b[0-9a-f]{16,}\b"), "<HEX>"),
    (re.compile(r"(?<![A-Za-z])-?\d+(?:\.\d+)?(?![A-Za-z])"), "<NUM>"),
]


def mask(msg: str) -> str:
    for rx, token in MASKS:
        msg = rx.sub(token, msg)
    return msg


class TemplateMiner:
    """Uses Drain3 if installed; otherwise a simple mask-based fallback.

    Drain groups lines that have the same length and same leading words, and
    replaces the words that differ with <*>. The fallback just replaces numbers,
    ids, IPs and hex strings with placeholders, which is enough for 2k samples.
    """

    def __init__(self) -> None:
        try:
            import drain3  # type: ignore  # noqa: F401
            self.engine = "drain3"
        except ImportError:
            self.engine = "mask-fallback"

    @staticmethod
    def _new_drain():
        from drain3 import TemplateMiner as Drain  # type: ignore
        from drain3.template_miner_config import TemplateMinerConfig  # type: ignore

        cfg = TemplateMinerConfig()
        cfg.drain_sim_th = 0.5          # how similar two lines must be to share a template
        cfg.profiling_enabled = False
        return Drain(config=cfg)

    def mine(self, source: str, messages: pd.Series) -> tuple[pd.Series, pd.Series]:
        masked = messages.map(mask)
        if self.engine == "drain3":
            drain = self._new_drain()     # a fresh tree per source, so systems never mix
            ids = [f"{source}-D{drain.add_log_message(m)['cluster_id']}" for m in masked]
            # Re-read the final templates (clusters keep generalising as lines arrive)
            final = {f"{source}-D{c.cluster_id}": c.get_template() for c in drain.drain.clusters}
            templates = [final[i] for i in ids]
            return pd.Series(ids, index=messages.index), pd.Series(templates, index=messages.index)
        ids = masked.map(lambda t: f"{source}-" + hashlib.md5(t.encode()).hexdigest()[:8])
        return ids, masked


# ---------------------------------------------------------------------------
# 4. Pipeline: read -> parse -> clean -> mine -> extract -> save
# ---------------------------------------------------------------------------
def read_lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return [RE_ANSI.sub("", ln).rstrip() for ln in text.splitlines() if ln.strip()]


def load_source(source: str) -> tuple[pd.DataFrame, dict]:
    pattern, parser = PARSERS[source]
    rows, total, failed = [], 0, 0
    for path in sorted(RAW.glob(pattern)):
        lines = read_lines(path)
        lines = list(dict.fromkeys(lines))               # drop exact duplicate lines
        total += len(lines)
        for ln in lines:
            r = parser(ln)
            if r is None:
                failed += 1
                continue
            rows.append(r)
    stats = {"lines": total, "parsed": len(rows), "failed": failed}
    return pd.DataFrame(rows), stats


def load_synthetic() -> tuple[pd.DataFrame, dict]:
    rows, total = [], 0
    for path in sorted((RAW / "synthetic").glob("*.jsonl")):
        for ln in read_lines(path):
            total += 1
            try:
                r = parse_synthetic_record(json.loads(ln))
            except (json.JSONDecodeError, ValueError):
                r = None
            if r:
                rows.append(r)
    return pd.DataFrame(rows), {"lines": total, "parsed": len(rows), "failed": total - len(rows)}


def ingest() -> pd.DataFrame:
    miner = TemplateMiner()
    frames = []
    print(f"[ingest] template engine: {miner.engine}")
    loaders = {s: (lambda s=s: load_source(s)) for s in PARSERS}
    loaders["synthetic"] = load_synthetic
    for source, loader in loaders.items():
        df, st = loader()
        if df.empty:
            print(f"[ingest] {source:<10} no data found, skipped")
            continue
        df["source"] = source
        df = df.sort_values("ts").reset_index(drop=True)
        df["event_id"], df["template"] = miner.mine(source, df["message"])
        if "error_code" not in df or df["error_code"].isna().all():
            df["error_code"] = df["message"].map(extract_error_code)
        else:
            df["error_code"] = df["error_code"].fillna(df["message"].map(extract_error_code))
        frames.append(df)
        print(f"[ingest] {source:<10} lines={st['lines']:>6} parsed={st['parsed']:>6} "
              f"failed={st['failed']:>4} templates={df['event_id'].nunique():>4} "
              f"range={df['ts'].min():%Y-%m-%d %H:%M} -> {df['ts'].max():%Y-%m-%d %H:%M}")

    events = pd.concat(frames, ignore_index=True)[EVENT_COLUMNS]
    events["latency_ms"] = pd.to_numeric(events["latency_ms"], errors="coerce")
    events["label"] = pd.to_numeric(events["label"], errors="coerce").astype("Int64")
    for c in ("error_code", "entity_id", "host"):
        events[c] = events[c].astype("string")
    return events


def main() -> None:
    events = ingest()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    events.to_parquet(OUT, index=False)
    print(f"[ingest] wrote {len(events):,} rows -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
