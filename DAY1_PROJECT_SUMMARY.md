# LogPulse: Day 1 project summary for the new team

Dec 8, 2026

Day 1 is finished: LogPulse reads logs from 4 systems, learns what normal looks like for each service, and flags problems early with proof. On our test data it warned before all 3 planted failures, up to 74 minutes early, with 0 false alarms on a harmless traffic spike. This page is the handover for anyone joining on Day 2.

## What LogPulse is

**The problem.** Servers and apps write thousands of log lines a minute. When something is about to break, the early signs are in those logs, but nobody can read them all in time.

**What we build.** A multi-agent system that reads the logs, notices what is not normal, and warns before a failure, always showing the log lines and numbers behind each warning. This is the Bosch hackathon brief: *Understand the logs. Predict the failure. Prevent the incident.*

**The milestones.**

| Milestone | Day | What it asks | Status |
| --- | --- | --- | --- |
| 1. Setup & Exploration | Day 1 | Load the data, understand log formats, find key services, events and metrics | Done |
| 2. Anomaly Detection | Day 1 | Log Analysis Agent, detect error spikes and unusual patterns, early warnings with evidence | Done |
| 3. Predict & Recommend | Day 2 | Correlation and prediction agents, predict failures, explainable recommendations | To do |
| End-to-end demo | Day 2 | Show the whole multi-agent flow | To do |

## How it fits together

![LogPulse architecture: Milestones 1 and 2 built, Day 2 dashed](docs/architecture.png)

Every step reads one shared file and writes the next, so each part can be built and tested alone. Day 2's three agents read `anomalies.json` and feed the same dashboard.

## Data we use

We load 45,368 log lines from 4 sources and 15 services; every line parses, with 0 failures. Three sources are real public samples from [Loghub](https://github.com/logpai/loghub); the fourth is synthetic data we generate with known failure times, so we can measure how early we warn.

| Source | What it is | Lines | Services | Message types | Error / fatal lines |
| --- | --- | --- | --- | --- | --- |
| Synthetic | Our 5 microservices (api-gateway, auth, order, payment, postgres-db), with CPU, memory, latency and request metrics | 39,368 | 5 | 40 | 1.6% |
| BGL | Blue Gene/L supercomputer; every line labelled normal or alert | 2,000 | 5 | 105 | 19.8% |
| HDFS | Hadoop storage cluster (NameNode, DataNode) | 2,000 | 2 | 16 | 0% |
| OpenStack | Cloud platform (nova-api, nova-compute, nova-scheduler) | 2,000 | 3 | 32 | 0% |

The synthetic day (2026-12-08) has 4 planted scenarios, stored in `data/raw/synthetic/incident_truth.json`:

- **S1 benign traffic spike**, 10:00 to 10:30: traffic triples but stays healthy. A trap: it must NOT raise an alarm.
- **S2 memory leak** on order-service, crash at 15:35.
- **S3 database cascade** starting at postgres-db, failure at 19:15.
- **S4 CPU saturation** on auth-service, failure at 21:20.

One finding to know: in BGL, 204 of the 347 FATAL lines are labelled normal. A log level alone is not a reliable alarm, which is why we compare against normal behaviour instead.

## Milestone 1: clean logs and a baseline of normal

Milestone 1 turns 4 different log formats into one clean table, then into 1-minute counts per service, and measures what normal looks like for each service.

1. **Parse** (`agents/ingest.py`). One regex per source cuts each line into fields. Synthetic logs are JSON, so they are mapped directly.
2. **Normalise.** All times become UTC. Level names are unified: WARNING to WARN, SEVERE to ERROR, CRITICAL to FATAL.
3. **Clean.** Blank lines, colour codes and exact duplicates are removed. Lines that fail to parse are counted, never silently dropped.
4. **Find message types** with Drain3, a standard log-template algorithm. `Received block blk_123 of size 67108864` and `Received block blk_456 of size 1024` become one type, `Received block <*> of size <*>`, with an `event_id`. Each source gets its own Drain tree.
5. **Extract** error codes (HTTP 500, exception names), entity ids (block, request, instance) and response time.
6. **Save** one table, `data/processed/events.parquet`, with the same 12 columns for every source: `ts, source, service, host, level, event_id, template, message, error_code, entity_id, latency_ms, label`.
7. **Window** (`common/features.py`). Count each service's logs, errors, warnings and fatals per minute, join CPU, memory, latency and request rate, and add rolling averages and trends. Output: `data/processed/windows.parquet`.
8. **Baselines** (`reports/eda.py`). For each service: the median minute (typical) and the 95th percentile (busy but still normal), using only minutes when the service was active.

The Data Explorer page in the dashboard shows all of this, including a slider that puts any raw line next to its parsed row.

## Milestone 2: anomaly detection with evidence

Seven small detectors look at every 1-minute window, and the Log Analysis Agent (`agents/anomaly.py`) turns their 1,222 raw hits into 226 clear anomalies in `outputs/anomalies.json`.

**The detectors.** Each one has a simple rule, so every alarm says exactly which rule fired.

| Detector | Reads | Fires when | File |
| --- | --- | --- | --- |
| Threshold | logs | error rate above 5% AND above 3x this service's normal (needs 2+ errors or a FATAL) | `agents/detectors/logs.py` |
| Z-score | logs | log volume or errors far from the usual level (median-based, so one spike can't fool it) | `agents/detectors/logs.py` |
| Isolation Forest | logs | a small ML model says the minute looks unusual overall (2% contamination) | `agents/detectors/logs.py` |
| New template | logs | a message type we have never or rarely seen appears | `agents/detectors/logs.py` |
| Threshold | metrics | CPU, memory or latency above a safe limit | `agents/detectors/metrics.py` |
| Z-score | metrics | a metric jumps far above its normal | `agents/detectors/metrics.py` |
| Trend | metrics | a metric keeps climbing, such as a memory leak | `agents/detectors/metrics.py` |
| Traffic classifier | load + health | traffic above 1.5x normal while errors, latency and CPU stay normal: marks it **benign** | `agents/detectors/traffic.py` |

**What the agent does, in order.**

1. Runs all detectors.
2. Ignores normal traffic: error, volume, CPU z-score and Isolation Forest hits inside a benign spike (plus 2 minutes either side) are dropped.
3. Drops one-off blips: a z-score hit must last 2+ minutes or be confirmed by another detector within 2 minutes (279 dropped).
4. Merges repeats: same service and type within 2 minutes become one anomaly.
5. Scores severity: **high** if a FATAL line is present, 3+ detectors agree, or score is 0.85+; **med** if 2 agree or score is 0.6+; else **low**. Isolation Forest alone with no errors is capped at med.
6. Attaches evidence: up to 5 real log lines (errors first), the numbers (error rate, CPU, memory, latency), the time window, and which detectors agreed.
7. For synthetic data, works out lead time: minutes between the warning and the known failure.
8. Validates every row against the shared contract in `common/schemas.py` and writes `outputs/anomalies.json`.

`reports/day1_report.py` then scores the result against the known labels and writes `outputs/day1_report.md`.

## Code map

The code is on GitHub at [siidakk/LogPulse](https://github.com/siidakk/LogPulse/tree/main), branch `main`. Day 1 was split three ways: A (data, detection), B (scenarios, UI, Advisor) and Codex (platform, ML). Every step reads and writes shared files, so you can work on one part without touching the others.

| File | What it does | Day 1 owner |
| --- | --- | --- |
| `pipeline.py` | Runs every step in order; `--day1` runs only the Day 1 steps. Day 2 steps (correlate, predict, recommend) run automatically once their `main()` exists | All |
| `agents/ingest.py` | Raw logs to `events.parquet`: regex parsers, level mapping, Drain3 templates | A |
| `agents/detectors/logs.py` | 4 log detectors: threshold, z-score, Isolation Forest, new template | A |
| `agents/anomaly.py` | The Log Analysis Agent: runs detectors, cleans up, merges, severity, evidence, lead time | A |
| `reports/eda.py` | Source summary, level mix, top templates, risky keywords, baselines | A |
| `reports/day1_report.py` | Precision and recall against labels; writes `outputs/day1_report.md` | A |
| `common/features.py` | `events.parquet` to 1-minute `windows.parquet` with rolling features | Codex |
| `common/schemas.py`, `common/io.py` | Shared data contracts (pydantic) and file paths; strict, so bad output fails loudly | Codex |
| `agents/detectors/metrics.py` | 3 metric detectors: threshold, z-score, trend | Codex |
| `agents/detectors/traffic.py` | Benign traffic-spike classifier | Codex |
| `tests/` | 31 tests with fixtures for features, metrics and schemas | Codex |
| `agents/predict.py`, `agents/recommend.py` | Empty, waiting for Day 2 | Codex |
| `scripts/gen_synthetic.py` | Generates the synthetic logs, metrics and `incident_truth.json` | B |
| `scripts/download_loghub.py` | Downloads the 3 Loghub 2k samples | B |
| `config/services.yaml` | The 5 synthetic services and how they depend on each other | B |
| `agents/advisor.py` | Ask Advisor: answers questions in plain English using Gemini, with a rule-based fallback | B |
| `app/Home.py`, `app/ui.py`, `app/pages/` | Streamlit dashboard: shell, shared helpers, 5 pages | B (Data Explorer: A; Early Warnings: Codex) |

**Generated files** (not in git; `data/` and `outputs/` are ignored): `data/processed/events.parquet`, `data/processed/windows.parquet`, `outputs/anomalies.json`, `outputs/day1_report.md`.

## Dashboard pages

The dashboard is a Streamlit app (`app/Home.py`). Pick the log source in the sidebar; **synthetic** shows the most, because only it has metrics and known failure times.

| Page | What it shows | Milestone |
| --- | --- | --- |
| Home | Totals and service health at a glance | both |
| Data Explorer | Sources, level mix, volume over time, top message types, raw line next to parsed row, risky keywords, baselines per service | 1 |
| Logs & Metrics | Log volume, error rate, CPU, memory, latency over time; shaded bands where anomalies were found; toggle for the planted failures | 1 and 2 |
| Anomalies | Summary numbers, filters (service, type, severity, detector), charts, the anomaly table; click a row to see its evidence; benign spikes vs real problems | 2 |
| Early Warnings | Synthetic: failures warned in advance (3/3), minutes of warning per failure, a timeline per scenario, proof the benign spike raised no alarm. BGL: labelled alert episodes caught (25 of 42) | 2 |
| Ask Advisor | Ask a question in plain English; built early for Day 2 recommendations | 3 (preview) |

## How to run it on your PC

The whole Day 1 run takes about 2 to 5 minutes on a laptop. Use Python 3.11; on Windows the command is usually `py` rather than `python`.

1. Get the code: `git clone https://github.com/siidakk/LogPulse.git`, then `cd LogPulse` (branch `main`).
2. Install: `py -m pip install -r requirements.txt`
3. Make the data (it is not in git):
    1. `py scripts/download_loghub.py` for the 3 Loghub samples.
    2. `py scripts/gen_synthetic.py --processed` for the synthetic logs, metrics and truth file (about 10 seconds).
4. Run the agents: `py pipeline.py --day1`
5. Open the dashboard: `py -m streamlit run app/Home.py`, then go to http://localhost:8501
6. Optional: `py -m pytest -q` runs the 31 tests. For the Advisor, set `GEMINI_API_KEY`; without it, the Advisor answers with rules.

On an 8 GB laptop the anomaly step can run out of memory; close browser tabs and run it again. `RUN.md` in the repo has the same steps.

## Results and weak spots

On synthetic data we warned before all 3 failures and raised no alarm during the benign spike; on real BGL logs we catch most problems but half the alarms are false.

| Failure (synthetic) | Root service | Failed at (UTC) | First warning | Minutes early |
| --- | --- | --- | --- | --- |
| S2 memory leak | order-service | 15:35 | 14:21, memory trend | 74 |
| S4 CPU saturation | auth-service | 21:20 | 21:02 | 18 |
| S3 database cascade | postgres-db | 19:15 | 18:58 | 17 |

| Source | Precision (alarms that were real) | Recall (real problems caught) |
| --- | --- | --- |
| Synthetic | 0.90 | 0.88 |
| BGL | 0.52 | 0.83 |

Scores are per 1-minute window per service, against the dataset labels; on synthetic data the threshold detector alone is right 99% of the time.

**Known weak spots.**

- **BGL false alarms.** BGL writes many routine FATAL lines, and a FATAL line makes an anomaly high severity. Correlation on Day 2 should cut these.
- **HDFS and OpenStack have no labels**, so we cannot score them.
- **Memory.** On an 8 GB laptop the anomaly step can run out of RAM, because BGL spans 7 months of 1-minute windows.

## What Day 2 builds on top

Day 2 is Milestone 3, Predict & Recommend, and it plugs in after `outputs/anomalies.json`.

- **Correlation agent** (`agents/correlate.py`, not created yet): group related anomalies across services into one incident and find the root service. `config/services.yaml` already lists which service depends on which (api-gateway calls auth-service and order-service; order-service calls payment-service and postgres-db).
- **Prediction agent** (`agents/predict.py`, empty): predict which service will fail next and when. The rolling features in `windows.parquet` (averages, slopes, z-scores) are ready for a model.
- **Recommendation agent** (`agents/recommend.py`, empty): turn an incident into a fix a person can act on, with the reason. `agents/advisor.py` already gives plain-English answers to build on.
- **Contracts already exist** for `Incident`, `Prediction` and `Recommendation` in `common/schemas.py`, with example files in `tests/fixtures/`. Write to those shapes and the pipeline and dashboard pick them up.
- **Wiring is ready:** `pipeline.py` already lists `correlate`, `predict` and `recommend`, and runs each one as soon as it has a `main()`.

The Day 1 decks and talk scripts (`LogPulse_Milestone1.pptx`, `LogPulse_Milestone2.pptx`) are with Sidak if you need the explanations in slide form.
