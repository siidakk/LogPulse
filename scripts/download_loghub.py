"""Download the Loghub 2k samples into data/raw/loghub/<source>/ (owner: Claude Pro B).

data/ is git-ignored, so every teammate runs this once:
    python scripts/download_loghub.py            # skips files that already exist
    python scripts/download_loghub.py --force    # re-download
Source: https://github.com/logpai/loghub (2,000-line samples of HDFS, BGL, OpenStack).
"""
from __future__ import annotations

import argparse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://raw.githubusercontent.com/logpai/loghub/master"
SAMPLES = {"hdfs": "HDFS", "bgl": "BGL", "openstack": "OpenStack"}  # folder -> Loghub name


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    for folder, name in SAMPLES.items():
        dest = ROOT / "data" / "raw" / "loghub" / folder / f"{name}_2k.log"
        if dest.exists() and not args.force:
            print(f"{folder:10} exists, skipped ({dest.relative_to(ROOT)})")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"{BASE}/{name}/{name}_2k.log"
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
        dest.write_bytes(data)
        n_lines = data.count(b"\n")   # outside the f-string: a backslash inside one needs Python 3.12+
        print(f"{folder:10} {len(data):>8,} bytes  {n_lines:>5} lines -> {dest.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
