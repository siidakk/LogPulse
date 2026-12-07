# How to run LogPulse (combined Day 1 build)

Run these from this folder in PowerShell.

```powershell
# 1. One-time setup
python -m pip install -r requirements.txt

# 2. Data (data/ is git-ignored, so each machine creates it)
#    Loghub 2k samples -> data/raw/loghub/{hdfs,bgl,openstack}/
#    (download HDFS_2k.log, BGL_2k.log, OpenStack_2k.log from github.com/logpai/loghub)
python scripts/download_loghub.py               # does that download for you (B)
python scripts/gen_synthetic.py --processed     # B's synthetic logs + metrics + truth (~10 s)

# 3. Run the agents (~1.5 min)
python pipeline.py --day1

# 4. Open the dashboard
streamlit run app/Home.py

# Optional
python -m pytest -q                              # Codex's tests
python -m agents.advisor "Why is CPU high on auth-service?"   # Advisor from the terminal
$env:GEMINI_API_KEY = "<key>"                    # Advisor uses Gemini; without it, rules
```

## What `pipeline.py --day1` does

| Step | Module | Owner | Output |
|---|---|---|---|
| ingest | `agents/ingest.py` | A | `data/processed/events.parquet` |
| features | `common/features.py` | Codex | `data/processed/windows.parquet` |
| anomaly | `agents/anomaly.py` + `agents/detectors/{logs,metrics,traffic}.py` | A + Codex | `outputs/anomalies.json` |
| day1_report | `reports/day1_report.py` | A | `outputs/day1_report.md` |

Day 2 steps (`correlate`, `predict`, `recommend`) are listed in `pipeline.py` and run automatically once their `main()` exists.
