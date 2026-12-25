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

**Progress:** Phase 0 complete · Phase 1 complete · Phase 2: 11/12 (P2-12 optional) · Phase 3 complete · Phase 4 complete · Phase 5 complete · Phase 6 complete · Phase 7 complete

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
- [x] ~~**P1-4 The model was trained on scrambled features (train/serve skew).** `ml/src/data_loader.py:80` selects~~
  columns by header name, so the model learned the wrong feature order. The scaler `mean[1]` is ≈19,867, a price, not a volume.
  Live inference (`backend/app/services/inference.py::_extract_features`) supplies the true order, so live z-scores are around −13 to +53.
  Depends on P1-1.
  - Fix: retrain on the corrected CSV. Regenerate `ml/checkpoints/*.pth` and `scaler_params.json`.
  - Done when: scaler means are prices for price columns and volumes for volume columns, and live z-scores are mostly within ±5.
  - ✅ **Done 2026-12-16:** fold 5 retrained on the corrected CSV with the per-fold scaler (P5-1). Best epoch 11 of 16: val accuracy
    60.84% (majority baseline 57.82%), macro-F1 0.465. Scaler means are ≈19,654 for prices and 1–18 for volumes. On 200 replay rows,
    99% of |z| ≤ 4.1, and every price z-score is ≤ 0.82. `best_deeplob_fold1-4.pth` were removed (trained on the old columns).
    Metrics: `ml/checkpoints/metrics.json`, `ml/README.md`. The model is weak: it predicts Neutral 78% of the time.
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
- [x] ~~**P2-9 AlertManager escalation never resets.** `alert_counts` only grows, so after 3 `SPOOFING` (or 5 `HEAVY_IMBALANCE`) alerts in a session's lifetime, every later one is escalated. Fix: count occurrences within a time window.~~
  - ✅ **Done 2026-12-16:** `AlertManager.escalate_severity` counts occurrences within `escalation_window_seconds` (60 s);
    `alert_counts` stays as the lifetime total for stats. Test: `test_escalation_resets_after_quiet_window`.
- [x] ~~**P2-10 The C++ engine does not make the backend faster.** It computes only the cheap core; the Python-only part (KMeans, detectors, GARCH) still runs per snapshot. `POST /engine/benchmark` measured C++ (gRPC round trip) at 0.28× the Python engine's speed on Docker Desktop/Windows. Fix: measure in the Linux deployment; then either move more of the Python-only part to C++ or drop the C++ path.~~
  - ✅ **Done 2026-12-16 (C++ made optional, Python is the default):** measured end to end through `SnapshotProcessor`
    inside the backend container (container-to-container gRPC, as deployed), 3,000 replay rows, after warm-up, with no
    sessions running: Python path 0.36–0.42 ms mean, C++ path 0.70–0.76 ms (two runs), so the C++ path is about **2× slower**.
    The C++ core replaces only 18% of the Python work (0.07 ms); the gRPC round trip for it is 0.28 ms, of which the C++
    compute is ~0.02 ms and the rest is transport (an empty RPC takes 0.13 ms p50). A first run gave 1.72 vs 2.77 ms; it
    was taken while replay sessions were still streaming through the same 1-CPU C++ container, so its absolute numbers
    were inflated (the ratio was similar). For scale: DeepLOB inference is ~7 ms per snapshot, so the whole analytics
    engine is ~5% of per-snapshot compute. `USE_CPP_ENGINE` now defaults to `false`; `cpp-analytics` is behind the compose
    profile `cpp`; CI builds it with `--profile cpp`. The C++ code and the parity tests are kept. `POST /engine/benchmark`
    compares the full Python engine with the C++ core only (documented); `backend/scripts/benchmark/engine_end_to_end.py`
    is the end-to-end measurement (run it with no sessions streaming). How to make C++ actually faster: P2-12.
- [x] ~~**P2-11 VPIN is always 0 on replay.** VPIN buckets need trade prints, and the L2 dataset has none (max 0.0 over 60k~~
  snapshots), so `vpin` and anything built on it (`vpin_max`, VPIN alerts) do nothing in REPLAY. Either estimate volume from
  book changes or hide VPIN when there are no trades.
  - ✅ **Done 2026-12-16 (by hiding it):** snapshots carry `vpin_available` (true once 10 trade-volume buckets exist); without
    trades `vpin` is 0 and the VPIN chart shows "n/a: this feed has no trade prints". Also fixed: VPIN was non-zero only on the
    snapshot that completed a bucket; the last value is now held. The live Binance depth stream has no trades either.
    Estimating volume from book changes is not done. Tests: `tests/test_vpin.py`.

- [ ] **P2-12 Make the C++ engine pay off (optional).** Measured on 3,000 replay rows (see P2-10), per snapshot: Python path
  0.36 ms = validate/prepare 0.06 + core 0.07 + extended 0.33 (rolling `np.std` ~0.12, sklearn `KMeans.predict` ~0.10 incl.
  input validation, advanced anomaly detectors ~0.10). C++ compute for the core is ~0.02 ms, but the gRPC hop costs 0.13–0.28 ms.
  The service design is what loses, not C++. In order of payoff per effort:
  1. **Python hot spots first (no C++):** incremental mean/variance instead of `np.std` over deques; KMeans prediction as a
     numpy argmin over the 4-D centroids (skips sklearn's per-call validation); vectorise the detector loops. Likely halves
     the Python path.
  2. **Run C++ in-process** with a pybind11 module built from `cpp_engine/src/analytics_engine.cpp` (replace the protobuf
     in/out types with plain structs; keep the gRPC server as a thin wrapper). Removes the 0.13–0.28 ms transport, so the core
     drops from 0.07 to ~0.02 ms.
  3. **Port the extended analytics to C++** (rolling stats, regime centroid lookup, detectors) behind the same module; keep
     KMeans *fitting* in Python (background, every 10 s) and pass the centroids in. Expected total well under 0.1 ms.
  4. Build fixes either way: `CMAKE_BUILD_TYPE=Release` (the image is built without optimisation flags) and lift the 1-CPU
     compose limit if the service stays.
  Context: DeepLOB inference is ~7 ms per snapshot, ~20× the whole analytics path, so none of this changes end-to-end latency
  much; it matters for running many sessions per backend.
  - 🟡 **Steps 1 and 4 done 2026-12-16** (branch `perf/analytics-engine`): `process_snapshot` 0.47 → 0.22 ms mean on this
    machine (6,000 replay rows, real clock), and the background KMeans refit 66 → 6.6 ms (single OpenMP thread; sklearn
    spread a 600 × 4 fit over 32 threads). Changes: refit under `threadpool_limits(1, "openmp")`; nearest-centre regime lookup
    in numpy instead of `KMeans.predict`; returns history in a contiguous ring buffer (`_RollingWindow`) instead of copying a
    3,000-entry deque three times per snapshot; the 20-price volatility window read from the deque's end; `math.isfinite` in
    the validator; the quote-rate count stops at the first timestamp older than 1 s. Outputs are unchanged:
    `scripts/benchmark/engine_golden.py compare` (deterministic clock, synchronous refit) matches the pre-change reference on
    all 6,000 snapshots; C++ parity 8/8. C++ image built with `CMAKE_BUILD_TYPE=Release`. Steps 2–3 not started: the whole
    Python path is now 0.22 ms against ~7 ms of DeepLOB inference per snapshot.

---

## Phase 3 — Security and multi-user isolation

- [x] ~~**P3-1 The WebSocket is unauthenticated, and every session takes a DB connection.** `/ws/{session_id}` is public, and each~~
  REPLAY session keeps a pooled connection for its whole life (`backend/app/services/pipeline.py:123`). The pool max is 10, so ten tabs exhaust the database.
  - Fix: require the auth cookie on the WebSocket handshake, and hold a connection only for each batch query, not the whole session. Cap sessions per user.
  - ✅ **Done 2026-12-15:** the handshake needs the `access_token` cookie (or a Bearer header) and closes with 1008 when it's missing or invalid, when the browser `Origin` isn't an allowed frontend or the same host, or when the session id isn't `[A-Za-z0-9_-]{1,128}` (`app/api/websocket.py`). `TEST_AUTH_BYPASS` maps token-less callers to user 0. `session_replay_loop` borrows a pooled connection only around each batch query. `MAX_SESSIONS_PER_USER` (default 5): at the cap, the user's least recently active sessions with no open WebSocket are ended; if all are connected the new socket is refused with 1008. Sessions with no WebSocket for `SESSION_DETACHED_TTL_SECONDS` (default 1800) are ended by the cleanup task. Lifecycle code in `app/services/session_lifecycle.py`; tests in `backend/tests/test_access_control.py`.
- [x] ~~**P3-2 No ownership checks.** Any logged-in user can control any session id, read other users' strategies and download every report.~~
  Fix: bind sessions and reports to `user.id` and check it in `app/api/{replay,sessions,strategy,reports}.py`.
  - ✅ **Done 2026-12-15:** a session records its owner (the JWT `sub`) on WebSocket create. `/replay/*`, `/sessions*`, `/strategy/*`, `/mode`, `/alerts/rules*` and `/alerts/history/{session_id}` answer **404** (`{"status":"error",...}`) for a missing or foreign session, so other users' session ids don't leak; `GET /sessions` lists only the caller's. The middleware puts the user id on `request.state.user_id`, read by `auth.get_current_user_id` (no DB hit). Reports are written to `REPORTS_DIR/users/<user_id>/`; `/reports` and `/reports/download/*` only see that folder. **Older reports directly in `REPORTS_DIR` are orphaned**: no longer listed or served; move one into `users/<id>/` to hand it to that user.
- [x] ~~**P3-3 `/mode` is global.** `backend/app/api/market.py:17-26`: one user switching to LIVE switches everyone.~~
  Fix: make mode a per-session setting, or restrict the switch to admins.
  - ✅ **Done 2026-12-15:** mode is `UserSession.mode`. `POST /mode` takes `session_id` (required; 400 without it) and only accepts `REPLAY`/`LIVE` (`SIMULATION`, which did nothing, is gone). `live_data_dispatcher` feeds only LIVE sessions and `live_grpc_loop` consumes while any session is LIVE. The ingestor still streams one symbol per process: **the most recent LIVE request sets it and every LIVE session receives it** (see P3-7). `runtime.mode` is now a summary (`REPLAY`/`LIVE`/`MIXED`) for `/health` and `/metrics`; `/metrics` adds `sessions_by_mode` and `live_symbol`. A new session can start LIVE with `/ws/{id}?mode=LIVE&symbol=...`. Frontend sends `session_id` and reads the mode back from the WebSocket `history` message.
- [x] ~~**P3-4 Path traversal in strategy profiles.** `backend/app/api/strategy.py:118-121` builds a file path from the user-supplied~~
  `name`. Fix: validate it against `^[A-Za-z0-9_-]{1,64}$`, then resolve the path and confirm it stays inside `REPORTS_DIR`.
  - ✅ **Done 2026-12-15:** names are validated against that regex (400 otherwise), and the resolved path must stay inside the user's profile folder and `REPORTS_DIR`. Profiles are per user: `REPORTS_DIR/users/<user_id>/profiles/strategy_profile_<name>.json`. Profiles saved before this sit in `REPORTS_DIR` and are no longer loadable (orphaned, like old reports).
- [x] ~~**P3-5 Hard-coded DB credentials in scripts.** `backend/scripts/data/load_l2_data.py:7` and others.~~
  Fix: read them from env / `backend/.env`.
  - ✅ **Done 2026-12-15:** `load_l2_data.py` reads `DB_*` from env/`backend/.env`; the scripts with hard-coded URLs were removed.
- [x] ~~**P3-6 Session ids weren't validated.** Any string became part of a report file name (`trades_<session_id>_<ts>.csv`), so a crafted id could write outside `REPORTS_DIR`.~~
  - ✅ **Done 2026-12-15:** the WebSocket refuses ids outside `[A-Za-z0-9_-]{1,128}` (1008), `generate_trades_csv` re-checks the id, and report downloads must match `^trades_[A-Za-z0-9_-]{1,160}\.csv$` (400) inside the caller's folder (404 if absent).
- [x] ~~**P3-7 One live symbol for the whole process.** `market_ingestor` streams a single symbol, so one user's LIVE symbol change switches every LIVE session.~~
  Fix: let the ingestor stream several symbols and tag snapshots, then have `live_data_dispatcher` route by `session.symbol`.
  - ✅ **Done 2026-12-16:** new `SetSymbols` RPC in `proto/live.proto` (stubs regenerated). The ingestor runs one Binance stream per
    symbol (max `INGESTOR_MAX_SYMBOLS`); `ChangeSymbol` stays as a one-symbol alias. The backend sends the union of LIVE sessions'
    symbols on every mode change, session release and reconnect (`session_lifecycle.sync_ingestor_symbols`), falls back to
    `ChangeSymbol` against an old ingestor, and the dispatcher routes by `snapshot.symbol == session.symbol`. `/metrics` reports
    `live_symbols` (list) instead of `live_symbol`. Tests: `test_live_dispatcher_routes_by_symbol`,
    `test_ingestor_streams_the_union_of_live_symbols`, `market_ingestor/tests/test_symbols.py`. Checked against live Binance: BTCUSDT and ETHUSDT
    interleave on one stream, and a switch to SOLUSDT returns at once (cancelled clients close in the background) and drops
    the removed symbols' queued snapshots.
- [x] ~~**P3-8 Process-wide data endpoints show every session's data.** `/features`, `/snapshot/latest`, `/anomalies*`, `/trades/*`, `/lab/correlations`,~~
  `/alerts/history` and `/alerts/stats` read the shared `data_buffer` or analytics engine, so any user sees data from other users' sessions.
  Fix: serve them per session (with the P3-2 ownership check) once the engine is per session (P2-3).
  - ✅ **Done 2026-12-16:** the data endpoints take a required `?session_id=` and read that session's `data_buffer` (now a
    `SafeDataBuffer`) through `app/api/deps.py::owned_snapshots` (404 for missing or foreign). `/alerts/history` and `/alerts/stats`
    filter the audit log to the caller's sessions. The process-wide `state.data_buffer` is gone. The Microstructure Lab sends its
    session id; its "OFI" correlation feature and scatter axis were really OBI and are relabelled. Tests: `TestSessionScopedData`.
- [x] ~~**P3-9 Deleted users keep access until their token expires.** `get_current_user_id` trusts the signed JWT `sub` without a users-table lookup.~~
  Fix: short token lifetime plus refresh, or a cheap cached user lookup.
  - ✅ **Done 2026-12-16:** `auth.user_exists` checks the users table, caching each answer for `USER_CHECK_TTL_SECONDS` (60 s).
    `user_id_from_token` (middleware, `get_current_user_id`, WebSocket handshake) returns None for a deleted user, and the
    middleware answers 401 "User no longer exists". A failed lookup keeps the last known answer (or accepts) so a users-DB
    outage doesn't log everyone out; without `DATABASE_URL` the check is skipped. Tests: `tests/test_deleted_user.py`.

---

## Phase 4 — Concurrency and reliability

- [x] ~~**P4-1 WebSocket replacement race.** `ConnectionManager` keeps one socket per `session_id`~~
  (`backend/app/services/connections.py:23-32`), and several pages share a session id. When the old page's late `disconnect` arrives,
  it deletes the new socket and resets the model's 100-snapshot buffer.
  - Fix: `disconnect` should remove only the exact socket object that's closing. Clean up inference state only when the session ends, not on every socket close.
  - ✅ **Done 2026-12-15:** `ConnectionManager` keeps a set of sockets per session; `disconnect` removes only the closing socket, and
    `send_to_session`/`broadcast` reach every socket (failed sockets are dropped). Socket close no longer calls
    `inference_engine.cleanup_session`; the cleanup task in `app/main.py` and `DELETE /sessions/{id}` still do. `/metrics/dashboard`
    reports `active_websocket_connections` (open sockets) and `active_websocket_sessions`. Tests: `tests/test_connections.py`.
- [x] ~~**P4-2 Blocking work runs on the event loop.** The synchronous gRPC call, the torch forward and backward pass, and sklearn KMeans run inside async~~
  tasks, so one slow session stalls all of them. Fix: `await asyncio.to_thread(...)` or a bounded executor.
  - ✅ **Done 2026-12-15:** the worker runs the processor (gRPC, Python analytics, KMeans predict) and the DeepLOB prediction in `state.analytics_executor` (`ANALYTICS_WORKERS` threads, default 4) and awaits each snapshot before the next, so per-session order is kept. `state.inference_lock` serialises DeepLOB calls (shared model and parameter grads); each session's engine has its own lock. Strategies and custom alerts stay on the loop. Test: `test_worker_runs_off_loop_in_order_and_releases` (event loop keeps ticking during a blocking process call). `inference.py` is unchanged.
- [x] ~~**P4-3 Switching REPLAY→LIVE leaves replay loops running.** A session can then receive 2023 replay prices mixed with live ones.~~
  Fix: on a mode change, stop or restart each session's feeder task.
  - ✅ **Done 2026-12-15:** each session keeps its feeder in `UserSession.feeder_task`. `session_lifecycle.set_session_mode` cancels and awaits it, drains the session's raw and processed queues, clears its buffers and DeepLOB window, then starts the DB/CSV replay feeder (REPLAY) or none (LIVE, fed by the dispatcher). Session teardown cancels it too. Covered by `test_switch_to_live_stops_replay_feeder_and_back` and `test_set_session_mode_cancels_feeder_and_drains_queues`.
- [x] ~~**P4-4 Saved alert rules are lost on restart.** `AlertSystem.load_rules_for_session` (`backend/app/services/alerts.py:17`)~~
  is never called. Fix: call it when a session is created.
  - ✅ **Done 2026-12-15:** `AlertSystem` loads a session's saved rules lazily: synchronously on the first `get_rules`/`add_rule`, and
    on the first `evaluate` as a job on the background writer, so the event loop never waits for the DB. A late load can't overwrite
    newer `add_rule`/`clear_rules` state; a failed load is retried after 30 s. No change to `websocket.py`. Tests: `tests/test_alert_system.py`.
- [x] ~~**P4-5 A thread is spawned for every triggered alert.** `alerts.py:144` starts a `threading.Thread` for each DB write, on every snapshot,~~
  with no cooldown. Fix: add a per-rule cooldown and one background writer queue.
  - ✅ **Done 2026-12-15:** A matching rule fires (and is persisted) at most once per `ALERT_COOLDOWN_SECONDS` (default 30) per session.
    History writes go through one bounded queue (10 000 jobs, overflow dropped and counted) and a single `alert-writer` thread, started
    on first use; app shutdown drains and stops it. Tests: `tests/test_alert_system.py`.
- [x] ~~**P4-6 The ingestor queue is unbounded.** `market_ingestor/main.py:55` uses `SmartQueue(maxsize=0)`. Memory grows without limit~~
  while no backend is subscribed. Fix: bound the queue and drop the oldest entries.
  - ✅ **Done 2026-12-15:** `SmartQueue` is bounded by `INGESTOR_QUEUE_MAXSIZE` (default 1000, about 100 s of the 100 ms stream; must be
    ≥ 1). When full, `put_smart` evicts the oldest snapshot and never blocks; `get_stats()` counts drops. Tests: `market_ingestor/tests/test_smart_queue.py`.
- [x] ~~**P4-7 Saliency fails on CUDA.** cuDNN can't run LSTM backward in eval mode (`backend/app/services/inference.py:161,256`).~~
  Fix: use `torch.backends.cudnn.flags(enabled=False)` for the saliency pass, or compute saliency on CPU.
  - ✅ **Done 2026-12-15:** On CUDA the saliency forward and backward run inside `_saliency_backend`, which sets `cudnn.enabled = False`
    and restores it (under a lock, because the flag is process-wide). The forward must be included: `nn.LSTM` chooses its kernel at
    forward time. On CPU nothing changes. Verified on CPU only (no GPU here). Tests: `tests/test_saliency_and_stdio.py`.
- [x] ~~**P4-8 Windows console crash.** Emoji in log/`print` messages (for example `app/core/database.py`) raise~~
  `UnicodeEncodeError` on a cp1252 console. Fix: remove the emoji, or reconfigure stdout to UTF-8 at startup.
  - ✅ **Done 2026-12-15:** `backend/app/__init__.py` and the top of `market_ingestor/main.py` reconfigure stdout/stderr to UTF-8 with
    `errors="replace"` before anything else is imported. `import app.main` with `PYTHONIOENCODING=cp1252` or `python -X utf8=0`
    on a pipe no longer crashes. Tests: `tests/test_saliency_and_stdio.py`.
- [x] ~~**P4-9 `/health` ignores the database.** `backend/app/api/monitoring.py:33-40` computes `db_healthy` but never uses it,~~
  so the endpoint reports `healthy` when the database is down. It also only checks the asyncpg pool when the SQLAlchemy engine exists.
  Fix: include the DB status in `is_healthy` and `issues`, and return HTTP 503 when the service is degraded so load balancers react.
  - ✅ **Done 2026-12-15:** `/health` runs `SELECT 1` on the asyncpg pool (creating it if startup couldn't) and on the SQLAlchemy DB if
    `DATABASE_URL` is set, 3 s budget each, and returns 503 when degraded. Results are under `checks`; the old fields are unchanged.
    Stale data degrades health only while a session is `PLAYING`, so a fresh or idle backend stays healthy. The error rate is
    measured over about 5 minutes instead of since startup, so one bad spell doesn't fail health forever. With `TEST_AUTH_BYPASS=true`
    the pool check is skipped. Tests: `tests/test_health.py`.
- [x] ~~**P4-10 `live_data_dispatcher` puts raw live snapshots into `data_buffer`.** `pipeline.py` appends each raw LIVE snapshot to the~~
  process-wide buffer, next to the processed copies every session's worker appends, so `/features`, `/anomalies` and `/lab` mix raw and
  processed entries (and see each live tick N+1 times). Fix: drop the raw append, or keep a separate buffer for raw ticks.
  - ✅ **Done 2026-12-16:** with the process-wide buffer removed (P3-8), the dispatcher only feeds LIVE sessions' queues.
- [x] ~~**P4-14 `/health` reports only a mode summary.** Mode is per session now (P3-3); `/health` shows `mode` as `REPLAY`/`LIVE`/`MIXED`.~~
  `/metrics` has the per-mode counts (`sessions_by_mode`); add them to `/health` too when it is next reworked (P4-9).
  - ✅ **Done 2026-12-16:** `/health` returns `sessions_by_mode` next to the `mode` summary.
- [x] ~~**P4-20 Sessions without any open WebSocket never end.** The feeders refresh `session.last_activity` themselves, so a~~
  `PLAYING` session keeps running (and holds a DB connection, P3-1) after every tab has closed, and the 30-minute cleanup in
  `app/main.py` never removes it. Since P4-1 its DeepLOB window is also kept until then. Fix: also end sessions that have had no
  socket for N minutes (`ConnectionManager` knows when the last one closed).
  - ✅ **Done 2026-12-15:** fixed by the Phase 3 work (P3-1): sessions track `ws_connections`/`detached_since`, and `session_lifecycle.cleanup_stale_sessions` ends a session that has had no socket for `SESSION_DETACHED_TTL_SECONDS` (default 1800), releasing its DeepLOB window and strategy state.
- [x] ~~**P4-21 Drops are counted as errors.** `MetricsCollector.record_error` receives `queue_backpressure` (once per skipped~~
  snapshot while DB replay is throttled), `queue_full`, `live_queue_full` and WebSocket send failures. They inflate the error rate
  that `/health` uses to return 503. Fix: count drops separately from processing errors.
  - ✅ **Done 2026-12-16:** `metrics.record_drop` counts backpressure, full queues and failed WebSocket sends
    (`total_drops`, `drop_breakdown` in `/metrics`, `checks.dropped_total` in `/health`); only processing failures use
    `record_error` and the error rate.
- [x] ~~**P4-22 The WebSocket endpoint only unregisters on `WebSocketDisconnect`.** Any other exception in `app/api/websocket.py`~~
  (for example the initial `history` send failing) leaves the socket registered until a later send to it fails. Fix: call
  `manager.disconnect(websocket)` in a `finally`.
  - ✅ **Done 2026-12-15:** fixed by the Phase 3 work: `app/api/websocket.py` calls `manager.disconnect(websocket)` (and updates the session's socket count) in a `finally`.
- [x] ~~**P4-23 `GET /alerts/history?limit=0` returns the whole log.** `AlertManager.get_alert_history` (`app/services/analytics/core.py`)~~
  slices `[-limit:]`, and `[-0:]` is everything. `tests/test_integration.py::test_alert_history_respects_limit` fails whenever the
  engine has alerts. Fix: return `[]` for `limit <= 0`.
  - ✅ **Done 2026-12-15:** fixed on the Phase 2 branch: `AlertManager.get_alert_history` returns `[]` for `limit <= 0`.
- [x] ~~**P4-24 Backend tests reach a local database.** `tests/conftest.py` sets `DB_HOST=""`, but asyncpg then falls back to~~
  localhost, so when a TimescaleDB listens on 5433 the replay sessions started by the WebSocket tests stream real data. Results then
  depend on the machine (P4-23 fails in about 3 of 4 runs on the baseline too) and those sessions stay `PLAYING` across tests.
  Fix: point the tests at an unreachable host or stub the pool, and clean up sessions after each `TestClient`.
  - ✅ **Done 2026-12-16:** `tests/conftest.py` points the DB and the market ingestor at `127.0.0.1:9` (closed) with one DB
    attempt and no backoff, and an autouse fixture empties `session_manager.sessions` after every test.
    `tests/requires_services/conftest.py` removes those overrides for the tests that need real services.
    208 passed / 5 skipped in 4 of 4 runs with TimescaleDB running locally, about 45 s.

---

## Phase 5 — ML quality (after Phase 1)

- [x] ~~**P5-1 Normalisation leaks across CV folds.** The mean and std are computed on the whole dataset before `TimeSeriesSplit`~~
  (`ml/src/train.py:55`). Fix: fit the scaler on each training fold only.
  - ✅ **Done 2026-12-16:** `train.py` fits a z-score per fold on the rows that fold's training windows read, and writes
    `scaler_params_fold{k}.json`. Windows are built lazily. `--resume` continues a killed run from the last epoch.
- [x] ~~**P5-2 Choose the serving checkpoint deliberately.** Serving uses `best_deeplob_fold5.pth` without saying why.~~
  Record each fold's metrics in `ml/README` or a metrics file, and choose the checkpoint by validation score.
  - 🟡 **Partly done 2026-12-16:** `train.py` records per-fold metrics in `ml/checkpoints/metrics.json` and picks the served fold
    by validation macro-F1 (or `--serve-fold`). Only fold 5 has been trained: all five folds take ≈5.2 h on CPU. Still to do: run
    `python train.py` (all folds) and compare.
  - ✅ **Done 2026-12-16:** all five folds trained on the GPU (41 min). Accuracy beats the always-Neutral baseline on every
    fold (+0.8, +7.0, +4.7, +5.3, +3.5 points; macro-F1 0.37–0.49). `train.py` now serves the **latest** fold by default,
    not the best macro-F1: each fold is scored on a different period, and the Neutral share swings from 40% to 58%, so
    cross-fold scores mostly compare markets. The GPU fold 5 replaced the CPU one (same block: acc 61.31% vs 60.84%,
    macro-F1 0.481 vs 0.465; identical scaler). Fold table in `ml/README.md`; folds 1–4 checkpoints aren't committed.
- [x] ~~**P5-3 Remove the hard-coded `D:\` paths in `backend/scripts/data/prepare_csv.py:3-4`.** Take arguments instead.~~
  - ✅ **Done 2026-12-15:** `prepare_csv.py` takes `RAW OUT` arguments, uses `unit="ms"` and validates its output.

---

## Phase 6 — Strategy realism

- [x] ~~**P6-1 MarketMaking assumes instant passive fills.** Fix: model fill probability or queue position, or document that it's an upper bound.~~
  - ✅ **Done 2026-12-16:** `MarketMakingStrategy` rests one quote at the touch and fills it only when the market trades
    through it (bid fills when best bid < quote, ask when best ask > quote). Entry quotes are cancelled after
    `quote_timeout_seconds`; an exit quote one spread away is closed across the spread if it times out. On a 2-hour holdout
    slice the old version made +$1,267 on 14,950 round trips (100% winners); the new one makes −$302 on 235 (adverse
    selection). Also fixed: naive vs aware timestamps in the duration checks (`_parse_ts`). Tests: `tests/test_strategy.py`.
- [x] ~~**P6-2 Strategy thresholds depend on the broken scales above** (P2-1). Re-tune them after Phase 2.~~
  - ✅ **Done 2026-12-16:** measured every signal on 30k replay snapshots with the Python engine and the retrained model
    (`backend/scripts/strategy/measure_signals.py`). `ofi_threshold` 0.3 and `spoof_threshold` 0.6 were never reached,
    `confidence_threshold` 0.15 passed 75% of the time, and the 1.5% / 3% stop and target were never hit. New defaults sit near
    the 98th–99th percentile; the exit probability is configurable (`exit_confidence`). Checked on a separate 2-hour slice with
    `backend/scripts/strategy/backtest.py`. Strategy Arena sliders now cover the new stop/target range. Table:
    [backend.md § Paper trading](architecture/backend.md#paper-trading).
- [x] ~~**P6-3 No fees or slippage.** Paper PnL ignores trading costs. A 0.1% taker fee (≈ $20 per round trip at 0.5 BTC)~~
  exceeds every strategy's average trade, so the PnL the UI shows overstates results. Fix: add a configurable fee per side
  (maker/taker) to `_open_position`/`_close_position` and show gross and net PnL.
  - ✅ **Done 2026-12-16:** `maker_fee_pct` (0.02%) / `taker_fee_pct` (0.05%) per strategy config; market-making passive
    fills pay maker, everything else taker. `realized` is net; `gross_realized` and `fees` are reported per strategy and for
    the portfolio, in trade reports (`gross_pnl`, `fee`, `liquidity`) and on Market Predict ("REALIZED (NET)", fees below).
    Net of fees every strategy loses on the holdout slice (momentum +$131 gross → −$708 net). Slippage is still not modelled.
- [x] ~~**P6-4 Mean reversion loses on every slice measured** (−$175 and −$196 over two 2-hour slices, 40% winners), and VPIN,~~
  its toxicity filter, is always 0 on replay (see P2-11). Rethink the signal (e.g. a longer window than 100 snapshots ≈ 25 s)
  or switch it off by default.
  - ✅ **Done 2026-12-16 (switched off):** swept `mr_window` (new key) 100–2400 and z 2.0–3.0 on both slices. All 24 combinations lose
    after fees; the least bad is 1200/3.0 (−$166 / −$126), now the default. A new `enabled` key controls which strategies
    `PortfolioEngine.start()` starts, and mean reversion defaults to off. Also fixed: the Strategy Arena's per-strategy
    ACTIVATE button sent `is_active`, which was stored in the config and did nothing; it now enables and starts (or stops) the
    strategy. Tests: `TestEnableDisable` in `tests/test_strategy.py`.

---

## Phase 7 — Frontend, tooling and developer experience

- [x] ~~**P7-1 Frontend bundle is 5.4 MB in one chunk.** Fix: lazy-load pages (`React.lazy`), and split `plotly` and `lightweight-charts` into separate chunks.~~
  - ✅ **Done 2026-12-15:** protected pages are `React.lazy` routes; Plotly, lightweight-charts and React are separate vendor chunks (the CJS interop helper is pinned to the React chunk so the entry doesn't pull Plotly in). Initial load is now ~280 KB (entry 49 KB + React 228 KB) instead of 5.46 MB; Plotly (4.86 MB) loads only with a charting page. Not yet checked in a browser.
- [x] ~~**P7-2 Backend URLs are duplicated in 7 places.** `import.meta.env.VITE_BACKEND_HTTP || "http://localhost:8000"` is repeated in~~
  `pages/*` and `components/ControlsBar.jsx`, while `src/config/environment.js` exists but is never imported. Fix: use the config module everywhere.
  - ✅ **Done 2026-12-16:** `frontend/src/config/environment.js` (which existed but nothing imported) now exports `BACKEND_HTTP` and `BACKEND_WS`; all 15 inline copies import them. Dashboard, StrategyArena, SurveillanceDashboard and MicrostructureLab built their WebSocket URL from the HTTP URL, ignoring `VITE_BACKEND_WS`; every page now uses `BACKEND_WS`. Build and lint verified; not yet checked in a browser.
- [x] ~~**P7-3 Pin Python dependencies.** `backend/requirements.txt` is unpinned. Docker installs FastAPI 0.168 while the local venv has 0.128,~~
  and newer FastAPI changes `app.routes` (included routers are lazy). Fix: pin the versions, using `requirements.freeze.txt` as a starting point.
  - ✅ **Done 2026-12-15:** runtime deps pinned in `backend/requirements.txt` to the versions the suite was verified with; test tools moved to `requirements-dev.txt`; torch pinned (2.9.1) in the Dockerfile; ingestor pinned. Unused `passlib` and `alembic` dropped; stale `requirements.freeze.txt` removed. Verified: 110 passed / 2 skipped inside the Python 3.11 Docker image with the pinned stack.
- [x] ~~**P7-4 Generated files are tracked in git.** `backend/reports/*.csv` and `backend/app/grpc_stubs/*_pb2*.py` are committed despite `.gitignore`.~~
  Fix: `git rm --cached` the reports. For the stubs, either commit them on purpose (and drop the ignore rule) or generate them in the Dockerfile and dev setup.
  - ✅ **Done 2026-12-15:** `backend/reports/` untracked (files kept locally, still git-ignored). gRPC stubs are now committed **on purpose** (the backend has no codegen step); the contradictory `*_pb2*.py` ignore rule was removed. `.claude/` (agent worktrees) ignored by git and Docker.
- [x] ~~**P7-5 The CSV replay dataset isn't in the Docker image.** The MarketPredict page uses `REPLAY_CSV_PATH` (default `data/l2_clean.csv`),~~
  which doesn't exist inside the container. Fix: mount `../data` into the backend service in `docker-compose.yml` and set `REPLAY_CSV_PATH`.
  - ✅ **Done 2026-12-15:** compose mounts `../data` read-only at `/data` in the backend service and sets `REPLAY_CSV_PATH=/data/l2_clean.csv`. Verified with `docker compose run --no-deps backend`: the path exists and has the corrected header.
- [x] ~~**P7-6 `backend/.env.example` is out of date.** It repeats the C++ block and lists `PROCESSED_QUEUE_SIZE`, which nothing reads.~~
  It also leaves out `REPLAY_CSV_PATH`, `REPORTS_DIR`, `MARKET_INGESTOR_*` and `S3_*`. Fix: keep it in sync with `docs/reference/configuration.md`.
  - ✅ **Done 2026-12-16:** `backend/.env.example` rewritten to match the code and `docs/reference/configuration.md`: duplicate C++ block and unused `PROCESSED_QUEUE_SIZE` removed; `MARKET_INGESTOR_*`, session limits, paths, `ANALYTICS_WORKERS` and `S3_*`/`AWS_*` added (optional ones commented out at their defaults). Checked by diffing it against every `os.getenv` in `backend/app`.
- [x] ~~**P7-7 No CI.** Add a workflow that runs `pytest`, `ruff`, the frontend build and the Docker builds on every PR.~~
  - ✅ **Done 2026-12-15:** `.github/workflows/ci.yml`: backend tests (Python 3.11), ingestor tests, frontend build (+ lint, non-blocking until P7-10) and `docker compose build`, on pushes to `main` and all PRs.
- [x] ~~**P7-9 Unused modules.** `backend/app/models/report.py` (`TradingReport`, which has its own `declarative_base`, so its table is~~
  never created) and `backend/app/schemas/requests.py` are imported nowhere. Fix: use them, for example to validate request bodies that are
  currently plain `dict`s, or delete them.
  - ✅ **Done 2026-12-16:** both deleted. `schemas/requests.py` described message types and modes the API doesn't have (`subscribe`, `backtest`) and used the Pydantic v1 `validator`; `TradingReport` mapped a table that was never created (reports are files). Typed request bodies are still worth adding for the `dict` endpoints, from the real shapes in `docs/reference/api.md`.
- [x] ~~**P7-10 Frontend lint has 42 errors and 6 warnings** (mostly `no-unused-vars`, e.g. `liveAlerts` in a page). CI runs~~
  lint with `continue-on-error`. Fix: clear the errors, then make the lint step blocking in `.github/workflows/ci.yml`.
  - ✅ **Done 2026-12-16:** 0 errors. `LiquidityGapChart` derives its fallback mid price from `data` instead of writing a ref during render; `Toast` declares its exit handler before the timer effect (and reads `onClose` through a ref, so inline callbacks don't restart the timer); MarketPredict picks its random session id in a lazy `useState` initialiser; `useAuth`/`AuthContext` moved to `contexts/useAuth.js` so `AuthContext.jsx` exports only the provider (Fast Refresh); unused state (`liveAlerts`, `vpinHistory`), props and catch bindings removed; `argsIgnorePattern: '^[A-Z_]'` so `icon: Icon` props count as used. The CI lint step is now blocking. Build verified; **not yet checked in a browser.**
- [x] ~~**P7-11 Five `react-hooks/exhaustive-deps` warnings.** `CanvasHeatmap`, `TradingViewChart`, `AuthContext`, `Dashboard`, `MarketPredict`. Several are deliberate mount-only effects (adding the deps would reconnect the WebSocket on every change). Fix each with a ref or `useCallback` and check in a browser.~~
  - ✅ **Done 2026-12-16:** `PADDING` (CanvasHeatmap) and the session-id helpers (AuthContext) moved to module scope;
    TradingViewChart reads the latest data through a ref when it recreates the chart. Two of the warnings were real bugs:
    MarketPredict's HUMAN/MACHINE toggle never reached the update loop (stale `throttle`), and Dashboard auto-started replay
    from a stale `currentMode` on every reconnect, including LIVE sessions; it now starts replay when the server's `history`
    message says REPLAY. `npm run lint` uses `--max-warnings 0`, so CI fails on new warnings. Not yet checked in a browser.
- [x] ~~**P7-8 The knowledge graph is stale.** `graphify-out/` still points at the old paths. Regenerate it (`/graphify . --update`).~~
  - ✅ **Done 2026-12-16:** `graphify update . --force` (code AST re-extraction, no LLM): 979 → 2,518 nodes, 617 of them under `backend/app/`; none from `.claude/` worktrees (ignored via `.gitignore`). The semantic/doc layer was not re-run; use `/graphify --update` in an assistant for that.
- [x] ~~**P7-12 Browser smoke test (first time the UI was driven).** Headless Chromium against the Docker backend and the Vite
  dev server, logged in as a fresh user, every page visited.~~
  - ✅ **Done 2026-12-16:** every page renders with no failed requests. Pages load lazily (P7-1), WebSocket URLs come from
    `BACKEND_WS` (P7-2), the hooks changes (P7-11) don't reconnect or error, the VPIN panel shows "n/a" (P2-11), and the
    Strategy Arena toggle enables mean reversion on the backend (P6-4). Fixed what it found (`397c564`): the toggle button
    kept showing ACTIVATE until the next strategy update (now updates on click); `ControlsBar` fetched replay metadata
    before the WebSocket had created the session, got a 404 and never retried, so the seek bar had no range on a fresh
    session (now retries for 10 s); four components used styled-jsx `<style jsx>`, which isn't installed (React warned;
    now plain `<style>`, same global CSS); "Order Book Imsbalance" typo.
- [x] ~~**P7-13 DeepLOB inference oversubscribes the CPU and computes saliency on every prediction.** torch's default thread
  count (one per host core: 16–24 here) ignores the backend container's 2-CPU limit, and every prediction ran a saliency
  backward pass that only the Microstructure Lab shows.~~
  - ✅ **Done 2026-12-16:** `INFERENCE_THREADS` (default 2) sets torch's thread count; saliency runs at most every
    `SALIENCY_INTERVAL_SECONDS` (default 1 s) per session, other predictions are forward-only (`torch.inference_mode`) and
    reuse the last top features; the scaler's safe std is computed once. Back-to-back in the container (2 CPUs): forward +
    saliency 49 ms mean at 16 threads → 2.7 ms at 2; forward only 0.9 ms. At the data's rate (1 snapshot / 0.25 s, 141
    predictions): mean 6.07 → 2.5–2.8 ms, max 172 → 16–23 ms; 1 and 2 threads are equal there (the remaining ~2 ms is waking
    the idle process). Probabilities are bit-identical across thread counts; the forward-only and saliency paths agree to
    ~3e-8. `scripts/benchmark/inference_bench.py`; test `test_saliency_is_throttled_and_probabilities_match`.
- [x] ~~**P7-14 The replay timeline showed invented anomalies.** `GET /replay/{session_id}/metadata` returned the first 15 distinct
  `l2_orderbook` timestamps as `anomaly_markers`, and `ControlsBar` drew them as red "Anomaly Event" marks.~~
  - ✅ **Done 2026-12-26:** markers are the snapshot times of the alerts in the session's own `AlertManager` history (DB replay
    only; empty until something is detected). `ControlsBar` polls the new `GET /replay/{session_id}/anomaly-markers` every 5 s,
    because metadata is fetched once, before anything has been detected. Limit: the latest 1000 alerts per session.
    Test: `tests/test_replay_anomaly_markers.py`. Not yet checked in a browser.
