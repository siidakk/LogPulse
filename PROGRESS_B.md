# Claude Pro B: Progress Log

Owner: Claude Pro B (Scenarios, Dashboard & Advisor). Plan: [`docs/plans/PLAN_2_ClaudePro_B_Scenarios_Dashboard_Advisor.md`](docs/plans/PLAN_2_ClaudePro_B_Scenarios_Dashboard_Advisor.md).
This file records what B has built, what teammates need to know, and what's still open. Newest entries at the top of each section.

## Where B's work lives (repo `siidakk/LogPulse`)

| What | Value |
|---|---|
| **Branch** | `b/day1-scenarios-dashboard-advisor` (based on A's `a/day1-ingest-detection` @ `cab4135`, so it merges cleanly) |
| **Commit prefix** | `[B]` in every commit subject |
| **Get it** | `git fetch origin && git checkout b/day1-scenarios-dashboard-advisor` |
| **See only B's changes** | `git diff origin/a/day1-ingest-detection...origin/b/day1-scenarios-dashboard-advisor --stat` |
| **B-owned files** | `config/services.yaml`, `scripts/gen_synthetic.py`, `app/Home.py`, `app/ui.py`, `app/pages/2_*.py`, `3_*.py`, `8_*.py` (later `7_*.py`), `agents/advisor.py`, `.streamlit/config.toml`, `PROGRESS_B.md`, `docs/plans/PLAN_2_*.md` |

**Run everything (from the repo root):**
```powershell
pip install -r requirements.txt
python scripts/gen_synthetic.py --processed   # B: synthetic logs + metrics + truth (data/ is git-ignored; deterministic, ~10 s)
python scripts/download_loghub.py             # Loghub 2k samples (data/ is git-ignored)
python pipeline.py --day1                     # ingest -> windows -> anomalies -> day1 report (~30 s)
$env:GEMINI_API_KEY="<key>"                   # optional; never commit it
streamlit run app/Home.py
```

## Status board

| Task | Status | Files |
|---|---|---|
| B1 Topology & generator design | ✅ Done | `config/services.yaml` |
| B2 Synthetic dataset + ground truth | ✅ Done | `scripts/gen_synthetic.py` → `data/raw/synthetic/*` (generated, git-ignored) |
| B3 Dashboard shell + Logs & Metrics page | ✅ Done, **verified on A's real outputs** | `app/ui.py`, `app/Home.py`, `app/pages/2_Logs_and_Metrics.py`, `.streamlit/config.toml` |
| B4 Anomalies page | ✅ Done, **verified on A's real outputs** | `app/pages/3_Anomalies.py` |
| B5 Real data + polish | ✅ Done: verified on `main` with all 4 sources, Codex's detectors and the Early Warnings page (see the `main` review below) | |
| B6 Advisor tools layer | ✅ Done (pulled forward from Day 2) | `agents/advisor.py` |
| B7 Advisor brain: rules + **Gemini** + CLI | ✅ Rules verified on real outputs; ✅ **live Gemini answer obtained** (slow under Google overload; 75 s budget + rules fallback) | `agents/advisor.py` |
| B8 Ask Advisor page | ✅ Done, verified on real outputs | `app/pages/8_Ask_Advisor.py` |
| B9 Actions page + Home health from predictions | ⬜ Not started (Home tiles already switch to predictions when the file exists) | `app/pages/7_Actions.py` |
| B10 Pitch, README, diagram | 🟡 Started: plain-English explainer page `docs/explainer.html` (also published as a shareable page) | `docs/explainer.html` |

---

## Early Warnings on real labelled logs: PR #2 (`b/early-warnings-bgl`, 2026-12-07)

The user asked for Early Warnings to work on a real dataset, not only synthetic. **BGL** labels every raw line (`-` = normal, otherwise alert), so B extended `app/pages/4_Early_Warnings.py` (Codex's page; delivered as a PR for review):
- alert lines on one service < 30 min apart = one episode → **143 alert lines → 42 episodes**
- **caught** = alarm on that service from 60 min before onset (never reaching into the previous episode) to 5 min after; **early** = ≥ 1 min before
- **result: 25/42 caught** (RAS KERNEL 21/21, RAS APP 4/21), **0 early**: the 2k sample is ~1 line every 2.5 h over 7 months, so there are no precursors to see. 50 of 134 BGL alarms have no alert nearby.
- HDFS / OpenStack 2k samples have **no labels** (checked in logpai/loghub), so the page says so instead of inventing lead times. Synthetic view unchanged.
- **Suggestion for A:** most misses are single `ciod: … Link has been severed` lines; a rule for known-bad templates would catch them.

## Review of `main` (`3bd3241`, 2026-12-07)

The team merged everything into `main` and closed the Day 1 gaps: traffic classifier, noise filter, CPU/mem baselines, Early Warnings page, `pipeline.py`, plus the fixes B asked for (HDFS service names match `services.yaml`; synthetic `status` → `HTTP_5xx` error codes; the 3 anomaly-merge breaks). B pulled `main` locally and ran it from scratch, with no adapter.

| Check | Result |
|---|---|
| `python pipeline.py --day1` | ✅ runs end to end in **~29 s**: 45,368 events → 1,085,354 windows → **226 anomalies** (was 1,462 before the noise filter) → Day 1 report |
| `pytest -q` | ✅ 31 passed |
| All 5 pages × 4 sources (AppTest) | ✅ no exceptions, every page ≤ 1.3 s |
| S1 harmless surge (10:00) | ✅ labelled `benign_traffic_spike` (low); Advisor explains it as legitimate load |
| S2 memory leak | ✅ first warning 14:21 (resource trend) → **74 min** before the 15:35 crash |
| S3 DB cascade | ✅ first warning 18:58 (postgres-db) → **17 min** before the 19:15 outage |
| S4 CPU overload | ✅ first warning 21:02 (auth-service latency) → **18 min** before the 21:20 outage |

**Still worth tuning (for A / Codex):**
- **Warm-up false alarms:** 00:00–07:11 on synthetic has ~10 anomalies (mostly IsolationForest `new_template` + z-score) before the detectors have a baseline. Suggest skipping the first ~30–60 minutes per service, or not flagging templates seen in the first hour.
- **BGL:** 126 of 135 BGL anomalies are *high*. Per-source severity thresholds would help.
- **BGL gap-fill:** 1,072,209 of 1,073,591 BGL windows (99.9%) are empty minutes. Fine at 2k lines; at real scale, cap gap-filling (e.g. ≤ 1 h) or use coarser buckets for sparse sources.
- `RUN.md`: B added a line pointing to `python scripts/download_loghub.py` for the Loghub step.

## Day 1

### B1: Topology & generator design ✅
- `config/services.yaml` lists every service with `source, env, version, team, tier, depends_on`.
  - Synthetic: `api-gateway → auth-service, order-service`; `order-service → payment-service, postgres-db`; `payment-service → postgres-db`.
  - OpenStack: `nova-api → nova-scheduler → nova-compute`.
  - HDFS: `dfs.DataNode → dfs.NameNode`, plus `dfs.FSNamesystem` (one-way edge to keep the graph acyclic).
  - BGL: `RAS APP → RAS KERNEL`.
- `depends_on` means "calls". Failures propagate **upstream** to the callers.
- **For A:** HDFS/BGL service names assume the component strings your parser emits (`dfs.DataNode`, `RAS KERNEL`, ...). If your names differ, tell B and B will rename the keys.

**JSONL schema** of `data/raw/synthetic/app_logs.jsonl` (for A's `ingest.py`):

| Field | Type | Notes |
|---|---|---|
| `ts` | ISO-8601 UTC string, ms precision | `2026-12-08T14:03:12.481Z` |
| `service` | str | one of the 5 synthetic services |
| `host` | str | e.g. `order-service-7f9c-2` |
| `level` | str | `DEBUG/INFO/WARN/ERROR/FATAL` (already normalised) |
| `message` | str | free text, run Drain3 on it |
| `request_id` | str | use as `entity_id`; **S3 chains share ids across payment→order→gateway** |
| `latency_ms` | float/null | |
| `status` | int/null | HTTP status |
| `label` | 0/1 | 1 = abnormal (S2–S4 windows) |
| `scenario` | null/`S1`..`S4` | ground-truth helper only. **Detectors must not use it.** |

### B2: Synthetic dataset with ground truth ✅
Run: `python scripts/gen_synthetic.py --processed` (seed 42, day 2026-12-08, takes ~10 s).

Outputs:
- `data/raw/synthetic/app_logs.jsonl`: **39,368 lines** (INFO 37,972 · ERROR 643 · WARN 512 · DEBUG 240 · FATAL 1); 1,682 labelled abnormal.
- `data/raw/synthetic/metrics.csv`: 7,200 rows (5 services × 1,440 min) with the contract metric columns plus `label` and `scenario`.
- `data/raw/synthetic/incident_truth.json`: `[{scenario, type, is_incident, root_service, affected_services, start_ts, failure_ts, end_ts, description}]`.
- `data/processed/metrics.parquet` (`--processed` flag): contract columns only, so Codex's `features.py` can use it right away. **A / Codex:** if ingest produces this file itself, drop the flag. Nothing else depends on it.

Scenarios (verified in the generated data):

| # | Window (UTC) | Type (`truth.type`) | Root | What the data shows |
|---|---|---|---|---|
| S1 | 10:00–10:30 | `benign_traffic_spike` (`is_incident=false`) | api-gateway | gateway req 430→1,460/min, CPU 44→57%, **error rate ~0.004 and p95 ~145 ms flat**; label=0 |
| S2 | 14:00–15:37, fail 15:35 | `memory_exhaustion` | order-service | deploy log 13:55 → mem 40→97% linear, GC-pause WARNs ramp, p95 rises from 15:00 (114→880 ms), errors from 15:15; FATAL `OutOfMemoryError` + OOM kill 15:35, restart 15:36; gateway 502s 15:35–15:37 |
| S3 | 19:00–19:25, fail 19:15 | `error_cascade` | postgres-db | 18:58 WARN long-running batch query → db `Connection pool exhausted` 19:00 → payment +1 min → order +2 min → gateway 504 +3 min; gateway error rate 0.9 from 19:15; recovery log 19:25 |
| S4 | 21:00–21:29, fail 21:20 | `cpu_saturation` | auth-service | 20:58 config change `bcrypt_cost=14` → CPU 31→99%, p95 80→2,100 ms, errors 0.3%→15%, thread-pool WARNs; outage 21:20–21:28 (gateway 503s); autoscaler log 21:28 |

`truth.type` values match Codex's `predicted_failure_type` names (`memory_exhaustion`, `error_cascade`, `cpu_saturation`).
Root-cause breadcrumbs for the Advisor and Incidents page (deploy/config/batch-job log lines) are planted just before S2, S3 and S4.

### B3: Dashboard shell + Logs & Metrics page ✅
Run from the repo root: `streamlit run app/Home.py`. Needs `streamlit`, `plotly`, `pandas`, `pyarrow`, `pyyaml` (**Codex:** please add these to `requirements.txt`).

**`app/ui.py`: shared helpers for every page (A and Codex: use these on your pages):**

| Helper | What it does |
|---|---|
| `ui.setup_page(title, icon)` | `set_page_config` + shared CSS. Call first on every page. |
| `ui.sidebar() -> source` | Data-mode toggle (`outputs` / `fixtures`), source selector, pipeline-file checklist. Returns the selected source. |
| `ui.load_df(name)` / `ui.load(name)` | Load `events, metrics, windows, anomalies, incidents, predictions, recommendations, day1_report`. Cached, auto-reloads when the file changes, never crashes on a missing file (empty DataFrame / `None`). Timestamp columns parsed to UTC. |
| `ui.missing_note(name)` | Standard "waiting for X (owner Y)" message. |
| `ui.timeseries(source)` | Per-minute frame per service: `log_count, error_count` + metric columns. Uses `windows.parquet` if present, otherwise aggregates `events.parquet`, joins `metrics.parquet`. |
| `ui.service_colors(services)` | Stable colour per service (fixed slot from `services.yaml` order, so filtering never repaints). |
| `ui.severity_badge(sev)`, `ui.risk_badge(level)` | Icon + label strings (🔴 High / 🟠 Medium / 🟡 Low; risk 🔴/🟠/🟢). Colour is never the only signal. |
| `ui.SEVERITY`, `ui.RISK`, `ui.STATUS`, `ui.SERIES` | Palette (dataviz reference palette: categorical slots for services, reserved status colours for severity/risk). |
| `ui.kpi_row(dict)`, `ui.tile(title, body, color)`, `ui.evidence_block(evidence)` | KPI metrics row, coloured status tile, standard evidence renderer (log lines, metric snapshot, window). |
| `ui.style_fig(fig, height)` | Common plotly styling (recessive grid, 2px lines, unified hover, horizontal legend). |
| `ui.incident_truth()`, `ui.services_catalog()` | Ground truth + `services.yaml`. |

Fixtures dir can be overridden with env `LOGSENTINEL_FIXTURES_DIR` (B uses this to test on private mock data until Codex's fixtures land).

**`app/Home.py`:** KPI row (sources, log lines, services, anomalies, incidents, high-risk services; Day 2 values show "–" until their files exist), service health tiles (predicted risk on Day 2, worst anomaly severity on Day 1, plus version/team from `services.yaml`), **▶ Run pipeline** button (calls `pipeline.run()` if Codex's module exists, then clears the cache), and a pipeline-file status table.

**`app/pages/2_Logs_and_Metrics.py`:** filter row (services, panels, UTC time-range slider, ground-truth toggle, benign toggle) → small-multiple panels sharing the x-axis: log volume, log error rate, request rate, CPU, memory, latency p95. Lines are coloured per service. Anomaly windows are shaded bands on every panel (status colour by severity, green = benign), and ▼ markers on the top panel show the anomaly type/service on hover. Auto bucket size (1 min → days) keeps charts fast on long Loghub ranges. The **Show ground-truth failures** toggle (synthetic only) draws dashed lines at S2/S3/S4 failure times, for the demo walkthrough. Expanders: resampled data table, and a log-line browser (level filter + keyword search) over `events.parquet`.

### B4: Anomalies page ✅
`app/pages/3_Anomalies.py`:
- KPI row: anomalies (benign excluded), high severity, services affected, benign spikes explained, best early-warning lead time (from `lead_time_min`).
- Filter row: service, type, severity, detector.
- Charts: "Top affected services" (horizontal bars stacked by severity) and "Anomalies by type".
- Table sorted by severity, then time. **Click a row** → the evidence panel (log lines, metric snapshot, window, detector, score).
- **"Explained: not an incident"** section: benign spike tiles + a side-by-side comparison of the benign spike vs the worst real spike (rows: request rate, error lines/min, latency; same y-scale per row). This shows the traffic-vs-anomaly scenario visually.

**Testing:** all three pages pass Streamlit `AppTest` with no exceptions, on mock outputs built from the synthetic set (39,368 events, 17 anomalies incl. 2 benign). **Not yet checked by eye in a browser.** Run `streamlit run app/Home.py` and look over the charts before the checkpoint.

---

## Integration log: B ⇄ A (2026-12-07)

Ran A's real chain (`run_day1_A.py` from branch `a/day1-ingest-detection`) on B's synthetic data, then every dashboard page and the Advisor on those real outputs.

| Check | Result |
|---|---|
| A's `ingest.py` on B's JSONL | ✅ 39,368 lines parsed, **0 failed**, 40 templates (drain3) |
| A's stand-in `features.py` | ✅ 6,852 windows |
| A's `anomaly.py` | ✅ 249 anomalies (error_spike 118, volume_spike 111, new_template 20); best lead time 114 min |
| Home, Data Explorer (A), Logs & Metrics, Anomalies, Ask Advisor | ✅ all load with **no exceptions**; whole set renders in ~4 s |
| Advisor rules on real outputs | ✅ "Why is CPU high on auth-service?" → trigger `Config reloaded: bcrypt_cost=14`; "Why is order-service memory so high?" → trigger `Deployed order-service version 3.2.7` |

**Fixes B made during integration:**
1. `ui.timeseries`: A's windows already carry a log-based `latency_p95_ms`, so joining metrics created duplicate `_x/_y` columns. Metrics now take precedence over same-named log columns.
2. Logs & Metrics page **froze (>180 s)** with 249 anomalies: `fig.add_vrect(row="all")` is O(n²) in plotly. Bands are now built as one shape list. The page is back under 2 s.
3. Advisor: A's detectors emit no CPU/memory anomaly types (that's Codex's `detectors/metrics.py`), so "why is CPU high" anchored on an unrelated 01:24 error spike. Added `Tools.metric_episode()` (peak + start of the climb). Metric questions now anchor on the metric's own rise and look for triggers before it.

**For A (please action, A owns these files):**
- `ingest.parse_synthetic_record` reads `error_code`, but B's JSONL has **`status`** (HTTP code). Suggest `error_code = str(status) if status and status >= 400 else None`.
- `volume_spike` fires 111 times on the synthetic set. S1 (the benign 10:00 spike) is among them until Codex's traffic classifier lands. Consider raising the z threshold or requiring ≥3 consecutive windows.
- `data/` is git-ignored, so teammates must run `python scripts/gen_synthetic.py --processed` before `run_day1_A.py`. `--processed` also writes `data/processed/metrics.parquet` (CPU/mem/latency/req panels and the Advisor's metric questions need it; A's ingest doesn't produce it).

**For Codex:**
- `common/schemas.py` and `common/features.py` on A's branch are A's **stand-ins**; replace them with yours.
- Contract clash still open: windows' log-based `error_rate` vs metrics' request `error_rate` → suggest `req_error_rate`.
- Add `.env` and `.streamlit/secrets.toml` to `.gitignore` (Gemini key safety).

---

## Full 4-source run on `integration/day1` (2026-12-07)

Downloaded the Loghub 2k samples (new helper: `python scripts/download_loghub.py`; `data/` is git-ignored, so each teammate runs it once). Ran the whole chain locally (anomaly step via B's in-memory adapter until the 3 breaks are fixed) and served the dashboard at `http://localhost:8501`.

| Step | Result |
|---|---|
| A ingest | HDFS 2,000 / BGL 2,000 / OpenStack 2,000 / synthetic 39,368 lines, **0 failed**; 16 / 105 / 32 / 40 templates → 45,368 events |
| Codex features | **1,085,354 windows** (BGL's 7-month span is gap-filled minute by minute) |
| A anomaly merge (+ Codex metric detectors) | 1,462 anomalies: BGL 937, HDFS 62, OpenStack 3, synthetic 460 |
| A Day 1 report | written |
| Page load times (AppTest, per source) | every page ≤ 1.5 s for every source, no exceptions; the 1M-row windows file is fine |

Full run time ≈ 75 s. **Note for A:** BGL gets 935 *high*-severity anomalies (550 `new_template`). Most BGL templates are rare by nature, so the template detector and the severity rules are too eager there. Consider per-source thresholds.

**Teammate quick start (any branch with all agents):**
```powershell
pip install -r requirements.txt
python scripts/download_loghub.py
python scripts/gen_synthetic.py --processed
python -m agents.ingest; python -m common.features; python -m agents.anomaly; python -m reports.day1_report
streamlit run app/Home.py
```

## Integration branch `integration/day1` (pushed 2026-12-07, commit `51904a4`)

Pushed at the user's request. It combines all three branches: B's branch (which already contains A's `cab4135`) + `codex/platform` (`2c9429d`), merged with `--allow-unrelated-histories`.
- Conflicts resolved as A and Codex asked: Codex's `common/schemas.py`, `common/features.py`, `requirements.txt`; `.gitignore` = A ∪ Codex + `.env` + `.streamlit/secrets.toml`.
- No changes to A's or Codex's other files, so the **3 blocking breaks below are still present** on this branch (`python -m agents.anomaly` crashes). A and Codex should fix them **on `integration/day1`** (or on their branches and re-merge).
- Get it: `git fetch origin && git checkout integration/day1`. Suggested: once the breaks are fixed, create `main` from this branch at the Day 1 freeze.
- B's own work continues on `b/day1-scenarios-dashboard-advisor` and gets merged into `integration/day1` as it lands.

## Integration review: A + B + Codex (2026-12-07)

Codex pushed `codex/platform` (`2c9429d`, C1–C3: schemas, `common/io.py`, fixtures, `features.py`, `detectors/metrics.py`, 31 tests). B trial-merged all three branches **locally only** (`local/integration-test`, not pushed), ran the full chain on the synthetic set, and tested every page.

**Merge status:** Codex's branch has **unrelated history** (needs `--allow-unrelated-histories`) and conflicts with A's branch in 4 files: `.gitignore`, `requirements.txt`, `common/features.py`, `common/schemas.py`. A and Codex both say: keep **Codex's** `common/*`. B used that, plus a combined `.gitignore`.

**What works when combined:**

| Check | Result |
|---|---|
| A ingest → Codex `features.py` on B's data | ✅ 39,368 events → 7,200 windows (metrics joined, all 5 services) |
| Codex `detectors/metrics.py` | ✅ 635 metric signals. Early warnings: order-service mem trend **14:21** (S2 fails 15:35, **74 min early**), postgres-db trend **19:10** (S3 outage 19:15), auth-service trend **21:14** (S4 outage 21:20) |
| All 5 pages (Home, Data Explorer, Logs & Metrics, Anomalies, Ask Advisor) | ✅ no exceptions, both in **outputs** mode (460 merged anomalies) and **fixtures** mode (Codex's fixtures) |
| Advisor on combined outputs | ✅ "Why is CPU high on auth-service?" → cpu_high 21:03 + trigger `bcrypt_cost=14` |
| Advisor on Codex's `recommendations.json` fixture | ✅ "What should I do?" → "Restore database pool capacity (postgres-db), confidence 87%, ~15 min, steps…". The Day 2 path works. |

**🔴 Blocking breaks: `python -m agents.anomaly` crashes once Codex's code is merged:**

| # | Break | Owner | Suggested fix |
|---|---|---|---|
| 1 | `agents/detectors/traffic.py` is an **empty file**; A's `codex_hits()` only catches `ImportError`, so `traffic.classify` raises `AttributeError`. | Codex (C4) / A | Codex: implement `classify(windows)`, or stub `def classify(windows): return []`. A: also catch `AttributeError`. |
| 2 | **Interface mismatch:** Codex's `metrics.detect()` returns `list[Anomaly]` (pydantic, `ts_start`). A's merger expects hit **dicts** with `window_start`, `score`, `detector`, `type`, `details`. | A + Codex agree | Simplest: A converts: `dict(source=a.source, service=a.service, type=a.type, window_start=a.ts_start, score=a.score, detector=a.detector, details=a.evidence.metrics)`. |
| 3 | **Schema strictness:** Codex's `Evidence.metrics` is `dict[str, float \| None]` with `extra="forbid"`; A's evidence puts `detectors_fired` (list) and `detector_details` (dict) in `metrics`, so A's `Anomaly(**a)` fails validation. | A + Codex agree | A: keep only numbers in `metrics` (e.g. `n_detectors`), or Codex: loosen to `dict[str, Any]`. |

B verified that with a throwaway in-memory adapter for #1–#3 (scratchpad only, no repo file changed), the chain completes and writes 460 valid anomalies.

**🟠 Quality issues (non-blocking):**
- Codex's z-score rule flags `|z| > 3` in **both directions** and on plain noise: `mem_high` fires at 00:10 with memory at 46%, and `cpu_high` at 01:16. That's 83 cpu_high + 67 mem_high, mostly false positives. Suggest: positive z only for `*_high`, plus a floor (e.g. value > 70%) or ≥3 consecutive minutes.
- S1 (benign 10:00 spike) still shows as `volume_spike` high, plus z-based `cpu_high`, until the traffic classifier (C4) lands.
- `requirements.txt` (Codex) pins `streamlit>=1.32` and `pandas<3`. B's pages use `width="stretch"` and dataframe row selection, which need a **recent Streamlit**. Please set `streamlit>=1.50`. B tested on Streamlit 1.62 / pandas 3.0, and the code also runs on pandas 2.x.
- Codex's `features.py` zero-fills quiet minutes: **1,078,154 windows** for BGL's 7-month span (per CODEX_WORKLOG). B's pages handle it, but loading ~1M × 51 columns is heavy for Streamlit. Consider not persisting all-zero BGL minutes, or B will add column-projected loading.
- A's Data Explorer ignores the fixtures/outputs toggle (always real data). Minor.
- There's still no `main` branch. Suggest the team creates `main` from the integrated result at the freeze.

---

## Gemini live-test log (2026-12-07)

The key authenticates (stored **only** in env vars, never in any file or commit). Models visible to the key: `gemini-3.8-flash`, `3.7-flash`, `3.6-flash`, `3.5-flash` (+ `2.5-flash` default).

| Run | Outcome |
|---|---|
| 1 | `gemini-3.8-flash` → HTTP 503 "high demand". Added retries + model fallback. |
| 2 | Model kept calling tools for 6 rounds without answering → forced a final answer on the last round (`toolConfig.functionCallingConfig.mode = NONE`). |
| 3 | Read timeout not caught → timeouts now count as "busy" (retry, then next model). |
| 4 | ✅ **Live answer** from `gemini-3.6-flash` (3.8 and 3.7 busy) after 13 tool calls over 7 rounds: correctly named the `bcrypt_cost 10→14` config change (deploy v1.9.0 at 20:58) as the cause of auth-service CPU at 99%, quoted the log line, and recommended reverting the cost/rolling back. **But it took several minutes** (overload retries + one 190 s round). |
| 5 | After the speed fixes: all Flash models busy → hit the **75 s budget** → `auto` mode answered with rules (deploy trigger still found). Total 99 s. |

**Speed/robustness fixes now in `agents/advisor.py`:**
- Per-answer time budget `ADVISOR_BUDGET_S` (default 75 s). Past it, `auto` mode falls back to rules with a visible note.
- The model that last answered is tried first (sticky per process: in Streamlit, only the first question pays the discovery cost).
- 1 retry per call, ≤40 s per call; 429/5xx/timeouts move on to the next model.
- Service-health snapshot + "which outputs don't exist yet" prefetched into the system prompt; the model is told 2–4 parallel tool calls usually suffice; max 6 rounds.
- `ADVISOR_DEBUG=1` prints each round's latency and tool calls to stderr.

**Demo advice:** Google's Flash models were overloaded during testing. For the demo, (a) pin a model that's responding: `$env:GEMINI_MODEL="gemini-3.6-flash"`; (b) warm up by asking one question before presenting; (c) if Gemini is slow on stage, switch the sidebar to **rules**. It gives the same 5-part answer offline and finds the same triggers.

---

## Day 2 (pulled forward)

### Decision: the Advisor LLM is **Google Gemini** (team decision, 2026-12-07)
- Key comes from env `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), or is pasted into the Ask Advisor sidebar (kept only in that browser session).
  - PowerShell: `$env:GEMINI_API_KEY="..."; streamlit run app/Home.py`
  - **Never commit the key.** Codex: please add `.env` and `.streamlit/secrets.toml` to `.gitignore`.
- Model: env `GEMINI_MODEL` if set; otherwise the Advisor lists the models the key can use and picks the newest stable **Flash** model (falls back to `gemini-2.5-flash`). Google's docs show inconsistent model names, so nothing is hardcoded.
- Uses the REST `v1beta/models/{model}:generateContent` endpoint with function calling, through Python's standard library: **no new dependency**. The model's own turns are sent back verbatim, which keeps the newer models' thought signatures valid during tool calls.
- If Gemini fails (no key, bad key, quota, network), `auto` mode silently falls back to rules with a visible note. The demo can never die on the LLM.
- Privacy: in Gemini mode, tool results (anomalies, log excerpts, metric stats) are sent to Google's API. Only the processed hackathon datasets are involved.

### B6: Advisor tools layer ✅ (`agents/advisor.py`)
`DataStore(mode)` reads the same files as the dashboard (outputs/fixtures). `Tools(store, source)` exposes plain functions used by **both** modes:

| Tool | Returns |
|---|---|
| `get_summary()` | log volume, time range, levels, anomaly counts by type, top anomalies, latest incident |
| `get_service_health()` | per service: anomaly count, worst severity, risk level/score/ETA (when predictions exist) |
| `get_anomalies(service, type, include_benign, limit)` | severity-sorted anomalies with trimmed evidence |
| `get_incident(incident_id="latest")` | root service, hypothesis, affected services, timeline |
| `get_prediction(service)` | risk, failure type, ETA, top factors |
| `get_recommendations(target, limit)` | actions, steps, confidence, recovery time, priority |
| `get_metric(service, metric, start, end)` | median, peak (+ time), last, ≤30 downsampled points (`cpu/memory/latency/errors/traffic`) |
| `search_logs(service, keyword(regex), level, start, end, limit)` | matching log lines |
| `find_triggers(service, before, minutes=90)` | deploy/config/batch/restart lines just before an anomaly, i.e. root-cause breadcrumbs (rules mode) |

### B7: Advisor brain ✅
- **Rules mode** (offline, always works). Intent router: *what should I do* / *risk & predictions* / *root cause & incident* / *benign spike* / *why is X high/slow* (metric + service extraction, with aliases like "db", "auth", "gateway") / *summary*. Answers use the fixed 5-part format: **What's happening / Why (root cause) / What to do / Confidence / Evidence**.
  - Day 1-safe: if incidents, predictions or recommendations don't exist yet, it says so and falls back to anomalies + a heuristic playbook (marked *heuristic*).
- **Gemini mode:** system prompt (answer only from tools, cite ids, quote logs, look for triggers, same 5-part format) + 8 function declarations + a loop of up to 6 tool-call turns + 8k-char cap per tool result + the last 6 chat turns as memory.
- **CLI:** `python -m agents.advisor "why is cpu high on auth-service?"` (`--mode auto|gemini|rules`, `--data outputs|fixtures`, `--source`, `--model`).
- **Python API (for teammates):** `from agents.advisor import Advisor; Advisor(source="synthetic").answer("...")` → `Answer(text, mode, evidence, tool_calls, note)`.

**Tested (rules mode, on mock outputs from the synthetic set):**

| Question | Result |
|---|---|
| "Why is CPU high on auth-service?" | cpu_high anomaly, CPU peak 99% vs median 35%, **trigger found: `Config reloaded: bcrypt_cost=14 (was 10)`**, scale-out hint |
| "Why is the order service using so much memory?" | mem peak 97.5%, **trigger found: `Deployed order-service version 3.2.7`**, OOM log quoted |
| "Was the 10am spike a problem?" | 2 benign spikes, "errors and latency stayed at baseline, no action" |
| "What's the root cause of the latest incident?" | no incidents.json yet → explains the most severe anomaly, with a note |
| "Which services are at risk?" | no predictions.json yet → anomaly-based proxy, Low confidence |
| "Summarise the logs" / "What should I do?" | counts, top anomalies, heuristic action |

**Gemini path:** tested with an invalid key → HTTP 400 handled → rules fallback with a note. A **live answer still needs a real key**: run `python -m agents.advisor --mode gemini "summarise the logs"` once the key arrives.

### B8: Ask Advisor page ✅ (`app/pages/8_Ask_Advisor.py`)
Sidebar: mode (auto / gemini / rules), key field (hidden if the env key is set), optional model override, clear chat. The page shows a mode badge (🤖 Gemini / 📏 Rules), lists which outputs exist, has 6 suggested-question buttons and `st.chat_input` with history. Each answer has an "Evidence trail" expander listing the tool calls Gemini made, plus fallback notes. Passes `AppTest` (button click + typed question, no exceptions).

---

## Decisions & notes for teammates
- **Repo location:** working in `C:\Users\vijay\Downloads\BGSW\logsentinel\`, laid out per plan section 0.5. Codex's scaffold (`common/`, `tests/fixtures/`) doesn't exist yet, so B's code doesn't depend on it.
- S1 rows are `label=0` on purpose: a benign spike is normal. Use `incident_truth.json` (`is_incident=false`) to check it's **not** flagged.
- Python here is 3.14 with pandas 3.0 and Streamlit 1.62 (plan says 3.11). Code avoids version-specific APIs. Use `width="stretch"`, not the deprecated `use_container_width`.
- ⚠️ **Contract clash, for Codex:** `windows.parquet` has a log-based `error_rate`, and `metrics.parquet` also has `error_rate` (request-based). Joining metrics into windows will collide. **Proposal:** in windows, rename the metric one to `req_error_rate`. B's pages use the log-based `error_count / log_count` only, so they work either way.
- The dashboard is built to degrade gracefully: every page shows a "waiting for X (owner)" note instead of crashing when a file is missing.

- Pages import `ui` (works under `streamlit run app/Home.py`, which puts `app/` on the path). When testing a single page with `AppTest`, add `app/` and the repo root to `sys.path` first.

## Open items / blockers
- ~~Gemini key live test~~ ✅ done (see the Gemini live-test log). Still to do: rehearse the demo questions in the UI with `GEMINI_MODEL` pinned.
- Next for B: **B9 Actions page** (Codex's `recommendations.json` fixture exists), **B10** pitch/README (explainer page done).
- ~~Waiting on Codex/A for Day 1 pieces~~ ✅ all landed on `main`.
- Day 2 inputs B needs: `incidents.json` (A), `predictions.json` + `recommendations.json` (Codex). The dashboard and Advisor already read the fixture versions.
