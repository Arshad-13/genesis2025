# Fix Plan

The list of every known defect and the plan to fix it, grouped into phases. Work through the
phases in order: later phases assume earlier ones are done. Phase 1 matters most, because the
platform's outputs mean nothing while the data is scrambled.

## How to use this file

- An open item looks like `- [ ] **ID** description`.
- When a fix is merged, tick the box **and** strike the text through, and add the date and PR or commit:
  `- [x] ~~**ID** description~~ — done 2026-12-15 (#12)`
- Don't delete finished items. They record what changed and why.
- Each item names where the problem is (`file:line` as of 2026-12-15) and what counts as done.
  Line numbers drift, so search for the symbol if a line has moved.
- Add new findings to the right phase with the next free ID. Don't reuse IDs.

**Progress:** Phase 0 complete · Phase 1: 5/6 done (P1-4 retrain pending) · Phases 2–7 open

---

## Phase 0 — Repository structure and hygiene

The file-system refactor (2026-12-15). Everything here is done; it's listed so the history is in one place.

- [x] ~~**P0-1** Split the 2,137-line `backend/main.py` monolith into the `backend/app/` package (`api/`, `core/`, `services/`, `models/`, `schemas/`, `grpc_stubs/`, `config.py`, `state.py`). `backend/main.py` is now a shim that keeps `uvicorn main:app` working.~~ — done 2026-12-15
- [x] ~~**P0-2** Replace the mutable module globals (`MODE`, `ACTIVE_SYMBOL`, `ACTIVE_SOURCE`, `engine_mode`, `cpp_client`) with one `RuntimeState` object in `app/state.py`.~~ — done 2026-12-15
- [x] ~~**P0-3** Delete the unused legacy pipeline code (`broadcast_loop`, `processed_broadcast_loop`, `analytics_worker`, `live_snapshot_ingest`, `simulation_queue`, `replay_buffer`, `processed_snapshot_queue`).~~ — done 2026-12-15
- [x] ~~**P0-4** Fix the duplicate function name `get_alert_history`. The engine audit-log route is now `get_engine_alert_history`; paths are unchanged.~~ — done 2026-12-15
- [x] ~~**P0-5** Rename top-level directories: `market-microstructure/` → `frontend/` and `model_building/` → `ml/`. Move `init_database.*` → `scripts/` and the dataset → `data/`.~~ — done 2026-12-15
- [x] ~~**P0-6** Keep one copy of each `.proto` contract, in `proto/`. Both services now generate stubs from it.~~ — done 2026-12-15
- [x] ~~**P0-7** Build every Docker image from the repo root, using a single root `.dockerignore`. The 1.17 GB CSV and `node_modules` are no longer sent to the Docker daemon.~~ — done 2026-12-15
- [x] ~~**P0-8** Remove hard-coded relative paths (`../l2_clean.csv`, `../model_building/...`, the `"reports"` working-directory dependency). Paths now come from `app/config.py` and `ml/src/paths.py`, with env overrides.~~ — done 2026-12-15
- [x] ~~**P0-9** Remove the self-import `from analytics_core import ...` inside `analytics/core.py`.~~ — done 2026-12-15
- [x] ~~**P0-10** Move tests that need live services to `backend/tests/requires_services/`, which pytest skips by default. Move data-loading helpers out of `tests/` into `backend/scripts/`.~~ — done 2026-12-15
- [x] ~~**P0-11** Consolidate the documentation into `docs/` with an index. Archive the old numbered docs and delete the duplicates (`.agents/docs`, `docs/arch copy.txt`).~~ — done 2026-12-15

---

## Phase 1 — Data correctness (do first)

The training data, the database and the live feed don't match. Until this phase is done, model
predictions, replay analytics and strategy P&L are not meaningful.

- [x] ~~**P1-1 The CSV header doesn't match the row layout.** `data/l2_clean.csv` header says~~
  `bid_price_1..10, bid_volume_1..10, ask_price_1..10, ask_volume_1..10, ts`, but each row is
  interleaved per level: `bp1,bv1,bp2,bv2,…,ap1,av1,…`. Every consumer that trusts the header is wrong.
  - Fix: rewrite the file with a correct header, and validate it (`bid_price_1 < ask_price_1`, prices ≫ volumes).
    `backend/scripts/data/load_l2_data.py` already parses the layout correctly and can serve as the reference.
  - Done when: a check script asserts the spread is positive and every price column is in the price range on a sample of rows.
  - ✅ **Done 2026-12-15:** header now matches the interleaved rows. Root cause: `prepare_csv.py` mislabelled the raw export (now fixed). `backend/scripts/data/fix_dataset.py` repaired the file (values byte-for-byte unchanged) and validates any file with `--check`. Original kept as `data/l2_clean.legacy.csv`.
- [x] ~~**P1-2 The database was loaded with scrambled columns.** `scripts/init_database.sh` and `.ps1` `COPY` columns by header position,~~
  so `l2_orderbook.bid_price_2` holds L1 bid volume, and so on. Depends on P1-1.
  - Fix: reload from the corrected CSV, or load with `load_l2_data.py`. Remove the `KNOWN ISSUE` banner from both scripts.
  - Done when: `SELECT bid_price_1, bid_price_2, ask_price_1 FROM l2_orderbook LIMIT 5` returns three prices in the right order.
  - ✅ **Done 2026-12-15:** `init_database.*` read the COPY column list from the CSV header and refuse the legacy header. DB reloaded: 3,730,870 rows, 0 crossed or misordered books. The 4 duplicate positional loaders were replaced by one name-based `load_l2_data.py`.
- [x] ~~**P1-3 Dataset timestamps are wrong.** `ts` runs 1970-01-20 08:48 → 09:03 (seconds parsed as milliseconds).~~
  The file has 3,730,870 rows, not the 1.3M the old docs claimed.
  - Fix: regenerate `ts` with the correct unit in `backend/scripts/data/prepare_csv.py`, and record the real time span in `data/README.md`.
  - ✅ **Done 2026-12-15:** the epoch was in **milliseconds** read as microseconds (not seconds as ms). Recovered exactly: data spans 2023-01-09 22:17:40.926 → 2023-01-20 18:10:48.672 UTC.
- [ ] **P1-4 The model was trained on scrambled features (train/serve skew).** `ml/src/data_loader.py:80` selects
  columns by header name, so the model learned the wrong feature order. The scaler `mean[1]` is ≈19,867, a price, not a volume.
  Live inference (`backend/app/services/inference.py::_extract_features`) supplies the true order, so live z-scores are around −13 to +53.
  Depends on P1-1.
  - Fix: retrain on the corrected CSV. Regenerate `ml/checkpoints/*.pth` and `scaler_params.json`.
  - Done when: scaler means are prices for price columns and volumes for volume columns, and live z-scores are mostly within ±5.
- [x] ~~**P1-5 The ingestor merges full snapshots as if they were diffs.** The Binance `depth20@100ms` stream sends complete~~
  top-20 snapshots, but `market_ingestor/binance_depth.py:16` merges them into persistent dicts. Levels that leave the book are never removed, so the book becomes crossed and stale.
  - Fix: replace the book on every message instead of merging.
  - ✅ **Done 2026-12-15:** `market_ingestor/binance_depth.py` replaces the book on every message, rejects crossed books and skips repeated `lastUpdateId`s. Unit tests in `market_ingestor/tests/`; checked against the live stream (40/40 uncrossed 20-level books).
- [x] ~~**P1-6 `exchange_ts` is the local clock.** `market_ingestor/binance_depth.py:46` sets it to `datetime.utcnow()`.~~
  - Fix: use the event time from the message, or name the field `received_ts`, so latency metrics are honest.
  - ✅ **Done 2026-12-15:** the stream has no event time (confirmed in Binance docs and live payload: only `lastUpdateId`, `bids`, `asks`). `exchange_ts` is now empty and `ingest_ts` is the UTC receive time.

---

## Phase 2 — Analytics correctness

- [x] ~~**P2-1 `spoofing_risk` scale mismatch.** It's produced on a 0–100 scale (`backend/app/services/analytics/core.py:1198`), but consumers assume 0–1:~~
  `spoof_threshold: 0.6` (`backend/app/services/strategy.py:31`, used at `:235`), the regime rule in `core.py:1324`,
  and the UI multiplying by 100 again (`frontend/src/pages/SurveillanceDashboard.jsx:255`).
  - Fix: choose one scale (0–1 recommended), convert at the producer, and update every consumer plus the C++ engine.
  - ✅ **Done 2026-12-15:** both producers (`AnalyticsEngine._compute_core`, `analytics_engine.cpp`) emit 0–1 (component weights ÷ 100, cap 1.0). The strategy threshold (0.6), `regime_rule` and `SurveillanceDashboard` were already 0–1; `SpoofingRiskChart.jsx` (which assumed 0–100) now scales ×100 for its % axis, and the alert-rule metric label says "0-1". No saved custom rules on `spoofing_risk` existed in the DB (checked read-only), so none needed migrating. Tests: `test_spoofing_regime.py`.
- [x] ~~**P2-2 Two conflicting regime labels.** `core.py:1067` sets `regime_label` from the KMeans regime id, then~~
  `core.py:1313-1337` overwrites it with a rule-based label that can disagree with the int `regime`.
  - Fix: keep both under different names (for example `regime_cluster` and `regime_label`), or drop one.
  - ✅ **Done 2026-12-15:** `regime` + `regime_label` are always the KMeans cluster and its name; the rule-based label is the new field `regime_rule` (`Calm`/`Stressed`/`Trending`/`Manipulated`). The backend reports the Python KMeans regime for both engines; C++'s own heuristic `regime`/`regime_label` stay consistent with each other but are only seen by direct callers. Documented in `docs/reference/api.md`.
- [x] ~~**P2-3 One analytics engine is shared by all sessions.** `app/state.py` creates a single `AnalyticsEngine` and a single~~
  C++ client. Stateful features (OFI deltas, VPIN buckets, rolling windows, spoofing history) mix data from every session.
  - Fix: keep engine state per session (one `AnalyticsEngine` per `UserSession`, or a session-id parameter in the C++ RPC).
  - ✅ **Done 2026-12-15:** each session's worker lazily creates its own `AnalyticsEngine` + `SnapshotProcessor` (`UserSession.analytics`) and releases them when it exits. The C++ server keeps one engine per `Snapshot.session_id` (new proto field; key `<session_id>:<random>`), freed by the new `ReleaseSession` RPC, with 15-min idle eviction and a 1,024 cap. `/alerts/history` and `/alerts/stats` now read a process-wide `AlertAuditLog` (entries carry `session_id`, `?session_id=` filter); `/anomalies/*`, `/trades/*` stay process-wide via `data_buffer`; `/engine/benchmark` uses throwaway state. Tests: `test_session_analytics.py`; smoke-tested with two live WebSocket sessions on the C++ engine (identical OFI series on identical rows).
- [x] ~~**P2-4 LIVE mode feeds the same snapshot through the engine once per session.** OFI comes out ≈ 0 and the quote-stuffing rate is inflated.~~
  Fix: compute analytics once per live snapshot and fan out the result. P2-3 also solves this.
  - ✅ **Done 2026-12-15:** solved by per-session state (P2-3): each session's engine sees each live snapshot once. Chosen over compute-once-and-fan-out to keep one code path for REPLAY and LIVE; the cost is one engine run per session per live snapshot (see `docs/architecture/backend.md`). The engine now copies its input, so the one dict shared by every session is no longer mutated. Test: `test_live_fan_out_each_session_sees_snapshot_once`. Not tested against the real Binance feed.
- [x] ~~**P2-5 The C++ engine is missing features the Python engine has.** It has no advanced anomalies (`detect_advanced_anomalies` is only called from tests),~~
  no volatility/GARCH output and no `liquidity_gaps` detail. Its OFI/OBI formulas also differ: it uses L1 only and divides by 1000 instead of 500
  (`cpp_engine/src/analytics_engine.cpp:69`). Switching engines therefore changes the numbers.
  - Fix: implement the missing features, or document which fields come only from Python and fill them on the Python side. Add a parity test that runs the same snapshots through both engines.
  - ✅ **Done 2026-12-15:** the Python engine is split into `_compute_core` (shared definitions, `CORE_FIELDS`) and `_compute_extended`. C++ now implements the same core (Cont OFI /500, 5-level weighted OBI, 20-mid volatility, the L1-cancellation spoofing rule; it used to count any large L1 order as an event) and returns the intermediates the Python side needs. With C++ active the backend calls `AnalyticsEngine.enrich(prepared, cpp_core)`, so regime, VPIN, GARCH/realised volatility, `liquidity_gaps`, every anomaly and the AlertManager come from Python for both engines and the schema is identical. Which engine computes what: `docs/architecture/components.md`. Parity: `test_engine_parity.py` checks 463 snapshots (synthetic + 200 real rows) against recorded C++ output (`tests/fixtures/cpp_core_parity.json`), and against a live engine when `CPP_PARITY_ADDR` is set (run and passing on 2026-12-15). Python also gained `SPREAD_SHOCK` (C++ had it); C++ dropped `LARGE_ORDER`.
- [x] ~~**P2-6 C++ OBI defaults to `20.0`** (`analytics_engine.cpp:28`) when the book is empty. It should be `0.0`.~~
  - ✅ **Done 2026-12-15:** defaults to `0.0`; invalid or crossed books now return the defaults without touching state. Checked live by `test_cpp_defaults_on_empty_book_recorded`.
- [x] ~~**P2-7 AlertManager deduplication almost never fires.** Dedup keys include changing numbers, and severity casing is inconsistent (`'MEDIUM'` vs `'medium'`)~~
  (`core.py:326` onward). Fix: build the key from type and level only, and normalise severity.
  - ✅ **Done 2026-12-15:** the dedup key is now `type|severity` (plus `side` when the alert has one, e.g. BID vs ASK spoofing); the message and numeric details are no longer part of it. Severity is always lowercase (`low|medium|high|critical`): the trade-anomaly producers were fixed and `AlertManager` normalises anything else (`normalize_severity`). The frontend already compared lowercase strings. `get_alert_history(0)` now returns `[]` instead of everything. Tests: `backend/tests/test_alert_dedup.py`.
- [x] ~~**P2-8 Strategies received the raw snapshot, not the processed one.** `pipeline.py` passed the raw snapshot to `process_signal`, so on the C++ path the strategies saw no `ofi`, `vpin` or `spoofing_risk` (the Python engine only "worked" because it mutated its input).~~
  - ✅ **Done 2026-12-15:** the worker passes the processed snapshot (found while doing P2-3).
- [ ] **P2-9 AlertManager escalation never resets.** `alert_counts` only grows, so after 3 `SPOOFING` (or 5 `HEAVY_IMBALANCE`) alerts in a session's lifetime, every later one is escalated. Fix: count occurrences within a time window.
- [ ] **P2-10 The C++ engine does not make the backend faster.** It computes only the cheap core; the Python-only part (KMeans, detectors, GARCH) still runs per snapshot. `POST /engine/benchmark` measured C++ (gRPC round trip) at 0.28× the Python engine's speed on Docker Desktop/Windows. Fix: measure in the Linux deployment; then either move more of the Python-only part to C++ or drop the C++ path.

---

## Phase 3 — Security and multi-user isolation

- [ ] **P3-1 The WebSocket is unauthenticated, and every session takes a DB connection.** `/ws/{session_id}` is public, and each
  REPLAY session keeps a pooled connection for its whole life (`backend/app/services/pipeline.py:123`). The pool max is 10, so ten tabs exhaust the database.
  - Fix: require the auth cookie on the WebSocket handshake, and hold a connection only for each batch query, not the whole session. Cap sessions per user.
- [ ] **P3-2 No ownership checks.** Any logged-in user can control any session id, read other users' strategies and download every report.
  Fix: bind sessions and reports to `user.id` and check it in `app/api/{replay,sessions,strategy,reports}.py`.
- [ ] **P3-3 `/mode` is global.** `backend/app/api/market.py:17-26`: one user switching to LIVE switches everyone.
  Fix: make mode a per-session setting, or restrict the switch to admins.
- [ ] **P3-4 Path traversal in strategy profiles.** `backend/app/api/strategy.py:118-121` builds a file path from the user-supplied
  `name`. Fix: validate it against `^[A-Za-z0-9_-]{1,64}$`, then resolve the path and confirm it stays inside `REPORTS_DIR`.
- [x] ~~**P3-5 Hard-coded DB credentials in scripts.** `backend/scripts/data/load_l2_data.py:7` and others.~~
  Fix: read them from env / `backend/.env`.
  - ✅ **Done 2026-12-15:** `load_l2_data.py` reads `DB_*` from env/`backend/.env`; the scripts with hard-coded URLs were removed.

---

## Phase 4 — Concurrency and reliability

- [ ] **P4-1 WebSocket replacement race.** `ConnectionManager` keeps one socket per `session_id`
  (`backend/app/services/connections.py:23-32`), and several pages share a session id. When the old page's late `disconnect` arrives,
  it deletes the new socket and resets the model's 100-snapshot buffer.
  - Fix: `disconnect` should remove only the exact socket object that's closing. Clean up inference state only when the session ends, not on every socket close.
- [x] ~~**P4-2 Blocking work runs on the event loop.** The synchronous gRPC call, the torch forward and backward pass, and sklearn KMeans run inside async~~
  tasks, so one slow session stalls all of them. Fix: `await asyncio.to_thread(...)` or a bounded executor.
  - ✅ **Done 2026-12-15:** the worker runs the processor (gRPC, Python analytics, KMeans predict) and the DeepLOB prediction in `state.analytics_executor` (`ANALYTICS_WORKERS` threads, default 4) and awaits each snapshot before the next, so per-session order is kept. `state.inference_lock` serialises DeepLOB calls (shared model and parameter grads); each session's engine has its own lock. Strategies and custom alerts stay on the loop. Test: `test_worker_runs_off_loop_in_order_and_releases` (event loop keeps ticking during a blocking process call). `inference.py` is unchanged.
- [ ] **P4-3 Switching REPLAY→LIVE leaves replay loops running.** A session can then receive 2023 replay prices mixed with live ones.
  Fix: on a mode change, stop or restart each session's feeder task.
- [ ] **P4-4 Saved alert rules are lost on restart.** `AlertSystem.load_rules_for_session` (`backend/app/services/alerts.py:17`)
  is never called. Fix: call it when a session is created.
- [ ] **P4-5 A thread is spawned for every triggered alert.** `alerts.py:144` starts a `threading.Thread` for each DB write, on every snapshot,
  with no cooldown. Fix: add a per-rule cooldown and one background writer queue.
- [ ] **P4-6 The ingestor queue is unbounded.** `market_ingestor/main.py:55` uses `SmartQueue(maxsize=0)`. Memory grows without limit
  while no backend is subscribed. Fix: bound the queue and drop the oldest entries.
- [ ] **P4-7 Saliency fails on CUDA.** cuDNN can't run LSTM backward in eval mode (`backend/app/services/inference.py:161,256`).
  Fix: use `torch.backends.cudnn.flags(enabled=False)` for the saliency pass, or compute saliency on CPU.
- [ ] **P4-8 Windows console crash.** Emoji in log/`print` messages (for example `app/core/database.py`) raise
  `UnicodeEncodeError` on a cp1252 console. Fix: remove the emoji, or reconfigure stdout to UTF-8 at startup.
- [ ] **P4-9 `/health` ignores the database.** `backend/app/api/monitoring.py:33-40` computes `db_healthy` but never uses it,
  so the endpoint reports `healthy` when the database is down. It also only checks the asyncpg pool when the SQLAlchemy engine exists.
  Fix: include the DB status in `is_healthy` and `issues`, and return HTTP 503 when the service is degraded so load balancers react.
- [ ] **P4-10 `live_data_dispatcher` puts raw live snapshots into `data_buffer`.** `pipeline.py` appends each raw LIVE snapshot to the
  process-wide buffer, next to the processed copies every session's worker appends, so `/features`, `/anomalies` and `/lab` mix raw and
  processed entries (and see each live tick N+1 times). Fix: drop the raw append, or keep a separate buffer for raw ticks.

---

## Phase 5 — ML quality (after Phase 1)

- [ ] **P5-1 Normalisation leaks across CV folds.** The mean and std are computed on the whole dataset before `TimeSeriesSplit`
  (`ml/src/train.py:55`). Fix: fit the scaler on each training fold only.
- [ ] **P5-2 Choose the serving checkpoint deliberately.** Serving uses `best_deeplob_fold5.pth` without saying why.
  Record each fold's metrics in `ml/README` or a metrics file, and choose the checkpoint by validation score.
- [x] ~~**P5-3 Remove the hard-coded `D:\` paths in `backend/scripts/data/prepare_csv.py:3-4`.** Take arguments instead.~~
  - ✅ **Done 2026-12-15:** `prepare_csv.py` takes `RAW OUT` arguments, uses `unit="ms"` and validates its output.

---

## Phase 6 — Strategy realism

- [ ] **P6-1 MarketMaking assumes instant passive fills.** Fix: model fill probability or queue position, or document that it's an upper bound.
- [ ] **P6-2 Strategy thresholds depend on the broken scales above** (P2-1). Re-tune them after Phase 2.

---

## Phase 7 — Frontend, tooling and developer experience

- [ ] **P7-1 Frontend bundle is 5.4 MB in one chunk.** Fix: lazy-load pages (`React.lazy`), and split `plotly` and `lightweight-charts` into separate chunks.
- [ ] **P7-2 Backend URLs are duplicated in 7 places.** `import.meta.env.VITE_BACKEND_HTTP || "http://localhost:8000"` is repeated in
  `pages/*` and `components/ControlsBar.jsx`, while `src/config/environment.js` exists but is never imported. Fix: use the config module everywhere.
- [ ] **P7-3 Pin Python dependencies.** `backend/requirements.txt` is unpinned. Docker installs FastAPI 0.168 while the local venv has 0.128,
  and newer FastAPI changes `app.routes` (included routers are lazy). Fix: pin the versions, using `requirements.freeze.txt` as a starting point.
- [ ] **P7-4 Generated files are tracked in git.** `backend/reports/*.csv` and `backend/app/grpc_stubs/*_pb2*.py` are committed despite `.gitignore`.
  Fix: `git rm --cached` the reports. For the stubs, either commit them on purpose (and drop the ignore rule) or generate them in the Dockerfile and dev setup.
- [ ] **P7-5 The CSV replay dataset isn't in the Docker image.** The MarketPredict page uses `REPLAY_CSV_PATH` (default `data/l2_clean.csv`),
  which doesn't exist inside the container. Fix: mount `../data` into the backend service in `docker-compose.yml` and set `REPLAY_CSV_PATH`.
- [ ] **P7-6 `backend/.env.example` is out of date.** It repeats the C++ block and lists `PROCESSED_QUEUE_SIZE`, which nothing reads.
  It also leaves out `REPLAY_CSV_PATH`, `REPORTS_DIR`, `MARKET_INGESTOR_*` and `S3_*`. Fix: keep it in sync with `docs/reference/configuration.md`.
- [ ] **P7-7 No CI.** Add a workflow that runs `pytest`, `ruff`, the frontend build and the Docker builds on every PR.
- [ ] **P7-9 Unused modules.** `backend/app/models/report.py` (`TradingReport`, which has its own `declarative_base`, so its table is
  never created) and `backend/app/schemas/requests.py` are imported nowhere. Fix: use them, for example to validate request bodies that are
  currently plain `dict`s, or delete them.
- [ ] **P7-8 The knowledge graph is stale.** `graphify-out/` still points at the old paths. Regenerate it (`/graphify . --update`).
