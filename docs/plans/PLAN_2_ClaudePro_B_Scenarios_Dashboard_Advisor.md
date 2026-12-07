# Plan 2 of 3: Claude Pro **B**, Scenarios, Dashboard & Advisor Lead

> **Paste this whole file into Claude Pro B at the start of every session.** Section 0 is shared and identical in all 3 plans. Sections 1–4 are B's own tasks.
> **This is an MVP.** Working end to end beats polished. If a task runs long, take the fallback and move on. **Never miss a freeze time.**

---

## 0. Shared Context (identical in all 3 plan files)

### 0.1 What we're building
**LogSentinel**, a 5-agent pipeline that turns historical logs (plus metrics) into anomalies, correlated incidents, failure predictions and recommended actions, shown in a Streamlit dashboard with a natural-language Advisor.
*"Understand the Logs. Predict the Failure. Prevent the Incident."*

### 0.2 Team split: equal load (~7 h build + 1 h joint rehearsal per member per day)
**Rule:** each member builds one agent per day **and** the dashboard page that shows it, so everyone has something visible to present on both days.

| Member | Role | Day 1 build ("Eyes") | Day 1 demo piece | Day 2 build ("Brain & Advisor") | Day 2 demo piece |
|---|---|---|---|---|---|
| **Claude Pro A** | Data, Detection & Correlation | Ingestion agent, EDA, log anomaly detectors, Day 1 report | Data Explorer page, log anomalies, `day1_report.md` | Correlation agent, timeline, evidence graph, validation | Incidents page (root-cause graph) |
| **Claude Pro B** | Scenarios, UI & Advisor | Synthetic dataset + ground truth, dashboard shell, Logs & Metrics + Anomalies pages | Walkthrough of the scenarios on the dashboard | Advisor agent, Ask Advisor page, Actions page, pitch | Advisor Q&A + pitch delivery |
| **Codex** | Platform & ML | Scaffold, schemas, fixtures, feature windows, metric detectors, traffic-spike classifier, Day 1 pipeline | `pipeline.py --day1` run + Early Warnings page | Prediction + Recommendation agents, Predictions page, orchestrator, Docker | Predictions page (risk + ETA) + Docker run |

### 0.3 Datasets
- **Repo 1: Loghub** (`github.com/logpai/loghub`). Use the **2k samples** for the MVP: `HDFS/HDFS_2k.log`, `BGL/BGL_2k.log`, `OpenStack/OpenStack_2k.log` (their `*_structured.csv` / `*_templates.csv` are the fallback parse).
- **Repo 2: _fill in URL_.** If it has CPU/memory/latency metrics, B writes a loader for it in place of synthetic metrics. If it's another log corpus, A adds one more parser.
- **Synthetic set (built by B):** 5 microservices, JSONL logs plus 1-minute metrics, with 4 scripted scenarios and `incident_truth.json` (our **known failure scenario for validation**). Loghub has no CPU/memory metrics and no cross-service cascade, so this set covers those scenarios.
- ⚠️ The sources come from different eras (BGL 2005, HDFS 2008, OpenStack 2017, synthetic 2026). **Analyse each source on its own timeline.** Never merge them onto one axis.

### 0.4 Agents & pages

| # | Agent | Code | Dashboard page | Owner | Built |
|---|---|---|---|---|---|
| 1 | Ingestion/Parser | `agents/ingest.py` | `1_Data_Explorer.py` | A | Day 1 |
| 2 | Log Analysis (Anomaly) | `agents/detectors/logs.py`, `agents/anomaly.py` (A) · `agents/detectors/metrics.py`, `agents/detectors/traffic.py` (Codex) | `2_Logs_and_Metrics.py`, `3_Anomalies.py` (B) · `4_Early_Warnings.py` (Codex) | A + Codex | Day 1 |
| 3 | Correlation | `agents/correlate.py` | `5_Incidents.py` | A | Day 2 |
| 4 | Prediction | `agents/predict.py` | `6_Predictions.py` | Codex | Day 2 |
| 5 | Recommendation | `agents/recommend.py` | `7_Actions.py` (B) | Codex | Day 2 |
| 6 | Advisor (NL) | `agents/advisor.py` | `8_Ask_Advisor.py` | B | Day 2 |
| - | Orchestrator | `pipeline.py` | "Run pipeline" button on `Home.py` | Codex | D1 (`--day1`), D2 (full) |

### 0.5 Repo layout (owner in brackets: only the owner edits a file)
```
logsentinel/
  common/schemas.py  common/io.py  common/features.py      [Codex]
  config/services.yaml                                     [B]
  config/playbook.yaml                                     [Codex]
  data/raw/loghub/...                                      [A]
  data/raw/synthetic/...  scripts/gen_synthetic.py         [B]
  data/processed/   outputs/                               (generated, git-ignored)
  tests/fixtures/  tests/test_*.py                         [Codex] (others add their own test files)
  agents/ingest.py  agents/detectors/logs.py  agents/anomaly.py  agents/correlate.py   [A]
  agents/detectors/metrics.py  agents/detectors/traffic.py  agents/predict.py  agents/recommend.py  [Codex]
  agents/advisor.py                                        [B]
  reports/day1_report.py                                   [A]
  notebooks/01_eda.ipynb                                   [A]
  app/Home.py  app/ui.py                                   [B]  (shell, shared styling: badges, cards, loaders)
  app/pages/1_Data_Explorer.py   5_Incidents.py            [A]
  app/pages/2_Logs_and_Metrics.py  3_Anomalies.py  7_Actions.py  8_Ask_Advisor.py  [B]
  app/pages/4_Early_Warnings.py  6_Predictions.py          [Codex]
  pipeline.py  Dockerfile  requirements.txt  run.ps1/run.sh [Codex]
```
Stack: Python 3.11, pandas, pyarrow, drain3, scikit-learn, networkx, streamlit (multipage), plotly, pydantic v2, pyyaml. The Advisor LLM is pluggable (any API key, or local Ollama), with a **rule-based fallback** so the demo never depends on a key.

### 0.6 Data contracts (do not change without telling all three, and update `tests/fixtures`)
**`data/processed/events.parquet`**: one row per log line
`ts` (datetime64 UTC) · `source` (hdfs|bgl|openstack|synthetic) · `service` · `host` · `level` (DEBUG|INFO|WARN|ERROR|FATAL) · `event_id` · `template` · `message` · `error_code` (nullable) · `entity_id` (nullable) · `latency_ms` (nullable) · `label` (0/1/null)

**`data/processed/metrics.parquet`**: 1-minute grain
`ts` · `source` · `service` · `cpu_pct` · `mem_pct` · `latency_p95_ms` · `req_rate` · `error_rate`

**`data/processed/windows.parquet`**: 1-minute windows per (source, service)
keys `source, service, window_start` · `log_count, error_count, warn_count, fatal_count, error_rate, unique_templates, new_templates` · joined metric columns · rolling `*_roll_mean_15`, `*_slope_15`, `*_z_30`

**`outputs/anomalies.json`**: list of
`{id, source, service, ts_start, ts_end, type: error_spike|volume_spike|new_template|latency_spike|cpu_high|mem_high|resource_trend|benign_traffic_spike, severity: low|med|high, score, detector: threshold|zscore|iforest|template|trend|traffic, evidence: {log_samples:[str], metrics:{...}, window:"..."}, lead_time_min (nullable, minutes before a known failure)}`

**`outputs/incidents.json`**: list of
`{incident_id, source, ts_start, ts_end, root_service, root_cause_hypothesis, affected_services:[], anomaly_ids:[], timeline:[{ts, service, event, ref}], graph:{nodes:[{id, type, label}], edges:[{src, dst, kind, weight}]}, confidence}`

**`outputs/predictions.json`**: list of
`{source, service, as_of, risk_score: 0-1, risk_level: High|Medium|Low, predicted_failure_type, eta_minutes (nullable), top_factors:[{feature, value, contribution}], confidence}`

**`outputs/recommendations.json`**: list of
`{id, target, action, steps:[], rationale, evidence_refs:[], confidence, expected_impact, est_recovery_min, priority}`

**`outputs/day1_report.md`**: generated by `reports/day1_report.py` (A).

### 0.7 Master schedule (H0 = start of each day; each member's task IDs refer to their own plan file)

**DAY 1: Build the System's Eyes**

| Time | Claude Pro A | Claude Pro B | Codex |
|---|---|---|---|
| H0–H1 | **A1** Download Loghub, document formats | **B1** Topology, `services.yaml`, generator design | **C1** Scaffold, schemas, fixtures, `app/pages/` folder. **Push by H0:45** |
| H1–H3 | **A2** Ingestion agent → `events.parquet` (**push H3**) | **B2** Generate synthetic logs, metrics, truth (**push H3**) | **C2** Feature window builder (fixtures first, real data at H3) |
| H3–H4:30 | **A3** EDA + baselines + **Data Explorer page** | **B3** `Home.py`, `ui.py`, **Logs & Metrics page** | **C3** Metric detectors (threshold, z-score, trend) |
| H4:30–H6 | **A4** Log detectors + `anomaly.py` merge | **B4** **Anomalies page** with evidence | **C4** Traffic-spike classifier, **Early Warnings page**, `pipeline.py --day1` |
| **H6** | **🔒 Day 1 integration freeze:** `python pipeline.py --day1` runs on real data, merged to `main` | | |
| H6–H7 | **A5** Validation vs truth + `day1_report.md` generator | **B5** Switch pages to real outputs, Home KPIs, polish | **C5** Smoke tests, lead-time numbers, integration fixes |
| H7–H8 | **All: rehearse the Day 1 demo (0.8) twice, record a backup screen capture** | | |

**DAY 2: Build the System's Brain & Advisor**

| Time | Claude Pro A | Claude Pro B | Codex |
|---|---|---|---|
| H0–H1 | **A6** Enrichment + dependency graph | **B6** Advisor tools layer (incl. `search_logs`) | **C6** Prediction labels + training set |
| H1–H3 | **A7** Correlation: grouping, lead-lag, root cause, timeline, graph | **B7** Advisor rule fallback + LLM mode + CLI | **C7** Prediction model, risk levels, ETA, factors |
| H3–H4 | **A8** Validate vs truth, tune root cause | **B8** **Ask Advisor page** | **C8** Recommendation agent + playbook |
| **H4** | **🔒 Day 2 integration freeze:** full `python pipeline.py` → all outputs valid | | |
| H4–H6 | **A9** **Incidents page** (timeline + evidence graph) | **B9** **Actions page** + Home health tiles from predictions | **C9** **Predictions page** + pipeline hardening |
| **H6** | **🔒 Feature freeze:** bug fixes only | | |
| H6–H7 | **A10** Bug fixes; stretch: full BGL/HDFS | **B10** Pitch script, README, architecture diagram | **C10** Docker build, Run-pipeline button hook, tests green |
| H7–H8 | **All: rehearse the final demo (0.9) twice against the Docker image** | | |

### 0.8 ✅ Day 1 demo output (checkpoint: must work by D1 H7)
Commands: `python pipeline.py --day1` then `streamlit run app/Home.py`

| # | Presenter | Time | What we show |
|---|---|---|---|
| 1 | Codex owner | 0:45 | Pipeline console: 4 sources ingested, rows parsed, templates mined, windows built, anomalies by type |
| 2 | A owner | 1:30 | **Data Explorer page:** formats of each source, time ranges, level mix, top templates, baselines → "key patterns we found" |
| 3 | B owner | 1:30 | **Logs & Metrics + Anomalies pages:** S2 memory leak, S3 cascade errors, S4 latency spike, each flagged with evidence (log lines, metric snapshot, window) |
| 4 | Codex owner | 0:45 | **Early Warnings page:** S2/S4 flagged *N minutes before* failure; S1 traffic spike classified as **benign** |
| 5 | A owner | 0:30 | `outputs/day1_report.md`: top 10 anomalies, affected services, precision/recall vs truth, what feeds Day 2 |

**Minimum bar / fallback:** if Loghub integration slips, demo the synthetic source alone (it carries all the scenarios). If that slips too, run the pages on `tests/fixtures` and show the EDA notebook for the real data.

### 0.9 ✅ Day 2 demo output (final: must work by D2 H7)
`docker run -p 8501:8501 logsentinel` → Home health tiles → **Incidents** (S3 root cause = postgres-db, timeline + evidence graph; A) → **Predictions** (High risk, ETA, top factors; Codex) → **Actions** (steps, confidence, recovery time; B) → **Ask Advisor** ("Why is CPU high on auth-service?", "What should I do?"; B). B delivers the 5-minute pitch; each owner drives their own page.

### 0.10 Git rules
One GitHub repo; branches `a/*`, `b/*`, `codex/*`; merge to `main` at every freeze. Only touch files you own (0.5). Commit small and often. A contract change means pinging the other two **and** updating `tests/fixtures`.

### 0.11 MVP cut line
**In:** 2k Loghub samples + synthetic set, batch processing, rules + simple ML, Streamlit, a single Docker image.
**Out:** streaming/real-time, Kafka/Elastic, Kubernetes, auth, fine-tuning, deep-learning log models, Grafana.
**Stretch, only if ahead:** LangGraph orchestration, the full HDFS/BGL datasets, SHAP.

---

## 1. Kickoff prompt for Claude Pro B
> You are the Scenarios, Dashboard & Advisor engineer on a 2-day hackathon MVP called LogSentinel. The plan above is the source of truth. Only edit files marked [B]. Build every page against `tests/fixtures` first, then switch to `outputs/` once the real files exist. Keep code simple and runnable (`python scripts/gen_synthetic.py`, `streamlit run app/Home.py`). Follow the time boxes in 0.7 and use the fallbacks when a task runs over. Start with task B1.

**Usage tip (Pro limits):** one task per chat. For page work, paste only sections 0.5–0.6 and the page you're editing.

---

## 2. DAY 1: Ground-truth data + dashboard shell + 2 pages (~7 h)

### B1. Topology & generator design (H0–H1) → `config/services.yaml`
- [ ] Synthetic topology: `api-gateway → auth-service`, `api-gateway → order-service → payment-service → postgres-db`, `order-service → postgres-db`.
- [ ] For every service: `source`, `env: prod`, `version`, `team`, `depends_on: [...]`. Also add OpenStack (`nova-api → nova-scheduler → nova-compute`) and HDFS (`NameNode`, `DataNode`) entries for A's enrichment.
- [ ] Fix the JSONL schema and **send it to A by H1**: `ts, service, host, level, message, request_id, latency_ms, status, label`.

### B2. Synthetic dataset with ground truth (H1–H3) → `scripts/gen_synthetic.py` · **push at H3**
- [ ] 24 h at 1-minute grain, fixed seed: diurnal `req_rate`, CPU/mem with noise, latency p95, error_rate, plus ~30–60k JSONL log lines with realistic templates (`GET /orders 200 in 45ms`, `Connection pool exhausted (active=50/50)`, `Upstream timeout calling payment-service after 3000ms`, `OutOfMemoryError: Java heap space`, `Service restarted (exit code 137)`, `GC pause 850ms`).
- [ ] Inject the 4 scenarios (`label=1` on affected lines and metric rows):

| # | Time | Scenario | Signal |
|---|---|---|---|
| S1 | 10:00–10:30 | **Benign traffic spike** | `req_rate` ×3 on gateway/order, CPU slightly up; error rate and latency flat. **Not an incident.** |
| S2 | 14:00→15:35 | **Memory leak**, order-service | `mem_pct` 40→97%, GC warnings ramp, latency rises from 15:00, OOM + restart at 15:35 |
| S3 | 19:00→19:15 | **Cascade**, root = postgres-db | pool exhausted 19:00 → payment errors +1 min → order timeouts +2 min → gateway 5xx +3 min → outage 19:15 |
| S4 | 21:00→21:20 | **CPU saturation → latency spike**, auth-service | CPU 55→99%, p95 80→2500 ms, error rate rising → outage 21:20 |

- [ ] Write `data/raw/synthetic/app_logs.jsonl`, `metrics.csv`, `incident_truth.json` (`[{scenario, root_service, affected_services, start_ts, failure_ts, type, is_incident}]`).
- **Fallback (if not done by H2:30):** 6 h of data, scenarios S1–S3 only (S4 can be added at H6–H7).
- **If Repo 2 has real metrics:** also write `scripts/load_repo2_metrics.py` → `metrics.parquet` in the contract shape.

### B3. Dashboard shell + Logs & Metrics page (H3–H4:30) → `app/Home.py`, `app/ui.py`, `app/pages/2_Logs_and_Metrics.py`
- [ ] `ui.py` (**push early, ~H3:30**, since A and Codex use it): `load(name)` with `@st.cache_data` and a sidebar `fixtures | outputs` toggle, `risk_badge(level)`, `severity_badge()`, `kpi_row(dict)`, `evidence_block(evidence)`, a consistent colour map per service.
- [ ] `Home.py`: title + tagline, source selector, KPI row (sources, log lines, services, anomalies, incidents, high-risk services; Day 2 numbers show "–" on Day 1), service health grid placeholder.
- [ ] **Logs & Metrics page:** per-source/service plotly time series (log volume, error rate, CPU, mem, latency p95) with anomaly windows as shaded bands coloured by severity.

### B4. Anomalies page (H4:30–H6) → `app/pages/3_Anomalies.py`
- [ ] Filters (source, service, type, severity, detector) → sortable table.
- [ ] Per anomaly: expander with `evidence_block` (log lines in a code block, metric snapshot, window, detector, score).
- [ ] "Explained, not an incident" section for `benign_traffic_spike`, side by side with a real spike (**the traffic-vs-anomaly scenario, shown visually**).
- [ ] Counts by type/service bar chart ("top affected services").

### B5. Real data + polish (H6–H7)
- [ ] Switch to real `outputs/`, fix broken visuals, Home KPIs from real data, check every page loads in under 3 s.

### 🎤 Your Day 1 demo piece
Step 3 in 0.8: on the Logs & Metrics and Anomalies pages, walk S2, S3 and S4 with evidence.

---

## 3. DAY 2: Advisor Agent + Ask Advisor & Actions pages + pitch (~7 h)

### B6. Advisor tools layer (H0–H1) → `agents/advisor.py`
- [ ] Plain functions over `outputs/*` and `events.parquet`: `get_service_health()`, `get_anomalies(service=None, type=None)`, `get_incident(incident_id="latest")`, `get_prediction(service)`, `get_recommendations(target)`, `get_metric(service, metric, start, end)`, `search_logs(source, service, start, end, keyword, limit=10)`.

### B7. Advisor brain (H1–H3)
- [ ] **Rule fallback (build first, required):** keyword/regex intent router → templated answers in the fixed format **What's happening / Why (root cause) / What to do / Confidence / Evidence**. It must handle:
  - "Why is CPU high?" / "Why is <service> slow?" → matching anomalies + incident root cause + prediction top factors
  - "What should I do?" → top-priority recommendations with steps, confidence and recovery time
  - "What's the root cause of the latest incident?" → `root_service` + hypothesis + timeline
  - "Which services are at risk?" → High/Medium predictions with ETA
  - "What's with the logs?" / "Summarise" → counts, top anomalies, top incident
- [ ] **LLM mode** (when an API key / Ollama is available): function-calling loop over the same tools. System prompt: *"Answer only from tool results; cite anomaly/incident ids and quote log lines; use the 5-part format."*
- [ ] CLI: `python -m agents.advisor "why is cpu high?"`.
- **Fallback:** if tool calling is flaky, use the LLM only to rephrase the templated answer.

### B8. Ask Advisor page (H3–H4) → `app/pages/8_Ask_Advisor.py`
- [ ] `st.chat_input` + history; suggested-question buttons; an "Evidence" expander under each answer; a mode badge (LLM / rules).

### B9. Actions page + Home health (H4–H6) → `app/pages/7_Actions.py`, `app/Home.py`
- [ ] Recommendation cards sorted by priority: action, steps checklist, rationale, evidence links (anomaly/incident ids), confidence bar, expected impact, est. recovery time.
- [ ] Home: health tiles coloured from `predictions.json`, plus a "Run pipeline" button calling `pipeline.run()` (Codex) with a spinner.

### B10. Pitch & README (H6–H7) → `DEMO.md`, `README.md`
- [ ] **5-minute pitch:** (0:30) problem → (0:45) architecture diagram of the 5 agents → (1:00) Eyes: S1 benign vs S2 early warning → (1:15) Brain: S3 cascade root cause on Incidents (A drives) → (0:45) Predict + Advise: Predictions (Codex drives), Actions, Advisor Q&A → (0:45) validation numbers + next steps.
- [ ] README: run steps (`docker build -t logsentinel .`, `docker run -p 8501:8501 logsentinel`), architecture, team split.
- [ ] Record a backup screen capture of the full demo.

### 🎤 Your Day 2 demo piece
Deliver the pitch, drive **Actions** and **Ask Advisor**.

---

## 4. Your handoffs at a glance
| You consume | From | When | You produce | For | When |
|---|---|---|---|---|---|
| scaffold, schemas, fixtures, `io.py` | Codex | D1 H0:45 | JSONL schema, `services.yaml` | A | D1 H1 |
| `anomalies.json`, `events.parquet` | A | D1 H3–H6 | synthetic data + `incident_truth.json` | A (ingest/validate), Codex (labels) | D1 H3 |
| `incidents.json` | A | D2 H3 | `app/ui.py` helpers | A, Codex (their pages) | D1 H3:30 |
| `predictions.json`, `recommendations.json`, `pipeline.run()` | Codex | D2 H3–H4 | Advisor, pitch, README | everyone / judges | D2 H7 |
