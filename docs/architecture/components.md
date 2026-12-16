# Components

The services other than the backend. For the backend, see [backend.md](backend.md).

---

## C++ analytics engine — `cpp_engine/`

A gRPC server on `0.0.0.0:50051` that implements `AnalyticsService` from
[`proto/analytics.proto`](../../proto/analytics.proto): `ProcessSnapshot` and `ReleaseSession`.

| File | Contents |
|---|---|
| `src/server.cpp` | gRPC server bootstrap; one `AnalyticsEngine` per `Snapshot.session_id` |
| `src/analytics_engine.{h,cpp}` | `AnalyticsEngine` (core features, heuristic regime, core anomalies) and `SessionRegistry` |
| `CMakeLists.txt` | Build; protoc generates `analytics.pb.*` and `analytics.grpc.pb.*` into `src/` at build time |

**State is per session.** The server keeps one engine per `session_id` (empty = a shared `default` state, for old
clients). The backend uses a unique key per session engine (`<session_id>:<random>`) and calls `ReleaseSession` when the
session ends. States idle for 15 minutes are evicted, and at most 1,024 are kept (least recently used goes first).

### Which engine computes what

The C++ engine computes only the **core** features, with exactly the same formulas as
`AnalyticsEngine._compute_core` in `backend/app/services/analytics/core.py`:

| Core field | Definition (both engines) |
|---|---|
| `ofi` | Cont-style L1 order-flow imbalance vs the session's previous snapshot, `clip(ofi / 500, −1, 1)` |
| `obi` | Level-weighted (bid − ask)/total over the top 5 levels, weights `exp(−0.5·i)`; `0.0` for an empty or invalid book |
| `microprice`, `divergence`, `directional_prob` | `(q_bid·ask + q_ask·bid)/(q_bid + q_ask)`; microprice − mid; `100 / (1 + exp(−2·divergence/0.01))` |
| `spread`, `best_bid`, `best_ask`, `q_bid`, `q_ask`, `mid_price` | L1 |
| `gap_count`, `gap_severity_score` | Levels (each side, top 10) with volume < 50; score `Σ (10 − i)·2` |
| `spoofing_risk` | **0–1**: `min(vol_volatility·0.5, 0.3) + min(events·0.05, 0.4) + size term (0.3 above 4× avg L1 volume, 0.15 above 2×)`, capped at 1 |
| `volume_volatility` | std/mean of the last 20 L1 volumes (after 6 of them) |
| `volatility`, `spread_z`, `spread_std`, `prev_avg_spread`, `avg_l1_vol`, `spoofing_*` | Intermediates the backend needs for the Python-only part; not sent to the UI |

A spoofing *event* is a large L1 order (> 3× the L1-volume EWMA) that drops below 0.3× at an unchanged price; the event
count decays by one every 10 snapshots.

**Everything else is computed in Python for both engines**: the KMeans `regime`/`regime_label`, `regime_rule`, VPIN and trade
metrics, `volatility_10s/60s/300s`, `garch_volatility`, the `liquidity_gaps` detail, every anomaly in the snapshot (with its detail
fields), the advanced detectors and the `AlertManager`. With the C++ engine active, the backend sends the validated snapshot to C++
and passes the C++ core to `AnalyticsEngine.enrich`, so the snapshot schema and values are the same whichever engine runs.
The C++ engine still fills `regime`/`regime_label` (a heuristic) and the core anomalies (`LIQUIDITY_GAP`, `SPREAD_SHOCK`, `SPOOFING`,
`HEAVY_IMBALANCE`, same type/severity rules as Python) for direct callers; the backend does not use them.

**Parity:** `backend/tests/test_engine_parity.py` replays 463 snapshots (synthetic scenarios plus 200 real `l2_orderbook` rows) through
the Python core and compares every core field with the C++ output recorded in `backend/tests/fixtures/cpp_core_parity.json`. With
`CPP_PARITY_ADDR=host:port` it also runs against a live engine, checks session isolation and compares the full backend pipeline on both
engines. Re-record the fixture with `backend/scripts/record_cpp_parity_fixture.py` whenever a core formula changes.

Switching engines mid-session (`/engine/switch`, or the fallback after 5 failures) resumes from the other engine's state for that
session, which missed the snapshots in between; OFI is off for one snapshot and the EWMA baselines re-converge.

**Performance:** the C++ engine accelerates only the cheap core; the backend still runs the Python-only part. Measured with
`POST /engine/benchmark` on Docker Desktop (Windows), a C++ call including the gRPC round trip was slower than the Python engine
(speedup 0.28). See FIX_PLAN P2-10.

**Build:** `docker compose build cpp-analytics` (from `backend/`). A local build needs gRPC and protobuf development packages; see the Dockerfile.

---

## Market ingestor — `market_ingestor/`

A Python gRPC server on port 6000 that implements `LiveFeedService` from [`proto/live.proto`](../../proto/live.proto):
- `StreamSnapshots(SubscribeRequest) → stream LiveSnapshot`: snapshots of every streamed symbol, tagged with `symbol`
- `SetSymbols(SetSymbolsRequest) → SetSymbolsResponse`: stream exactly this set (one Binance connection per symbol, at most
  `INGESTOR_MAX_SYMBOLS`; empty stops all). The backend sends the union of its LIVE sessions' symbols (FIX_PLAN P3-7).
- `ChangeSymbol(ChangeSymbolRequest) → ChangeSymbolResponse`: deprecated, same as `SetSymbols` with one symbol
- A `StreamSnapshots` call before any `SetSymbols`/`ChangeSymbol` starts `BTCUSDT`, as older backends expect.

| File | Contents |
|---|---|
| `main.py` | `LiveFeedServicer`, `SmartQueue`, server startup |
| `binance_depth.py` | `BinanceDepthClient`: connects to `wss://stream.binance.com:9443/ws/<symbol>@depth20@100ms` (spot) with reconnect backoff |
| `rpc_stubs/` | Generated from `proto/live.proto` at image build time |

Each Binance message is a complete top-20 snapshot, so the client replaces the book every message, rejects crossed books and
skips repeated `lastUpdateId`s. The stream carries no exchange time: `exchange_ts` is empty and `ingest_ts` is the UTC receive time.
The snapshot queue (`SmartQueue`) holds at most `INGESTOR_QUEUE_MAXSIZE` snapshots (default 1000, about 100 s of the stream). When it's
full, the oldest snapshot is dropped, so a consumer that connects late gets fresh data; `get_stats()` counts the drops.
Tests: `cd market_ingestor && python -m pytest tests`.

---

## DeepLOB model — `ml/`

Offline training for the price-direction model that the backend serves.

| Path | Contents |
|---|---|
| `src/model.py` | `DeepLOB`: three conv blocks (the last collapses the 40 features), an inception module (3 × 32 channels), LSTM(96→64), and a linear layer to 3 classes |
| `src/data_loader.py` | `DataHandler` (CSV → features and mid prices, z-score, 100-step windows) and a triple-barrier labeller (horizon 10, 100-step volatility window, threshold 1σ) |
| `src/train.py` | 5-fold `TimeSeriesSplit` with a scaler fitted per fold, focal loss (γ=2), Adam (lr 1e-3), up to 20 epochs with early stopping, window stride 10. `--folds`, `--resume`, `--benchmark`. Saves `best_deeplob_fold{k}.pth`, `scaler_params_fold{k}.json`, `metrics.json` |
| `src/evaluate.py`, `src/save_scaler.py`, `src/test_training.py` | Evaluation plots, scaler export, quick training smoke test |
| `src/paths.py` | Dataset and checkpoint locations (env overrides: `GENESIS_DATASET`, `GENESIS_CKPT_DIR`) |
| `checkpoints/` | `best_deeplob_fold5.pth` + `scaler_params.json` (the served pair; = `scaler_params_fold5.json`), `metrics.json` (all five folds), `train_log_allfolds.txt` |

**Input contract:** a tensor of shape `(N, 1, 100, 40)`: 100 snapshots × 40 features per snapshot, ordered
`[bid_price_i, bid_volume_i, ask_price_i, ask_volume_i]` for levels i = 1..10, z-scored with `scaler_params.json`.
**Classes:** 0 = down, 1 = neutral, 2 = up.

**Serving:** `backend/app/services/inference.py` loads `best_deeplob_fold5.pth` and the scaler from the first existing entry in
`ML_DIR_CANDIDATES` (`<repo>/ml` locally, `/app/ml` in Docker). It keeps a 100-snapshot window per session (freed when the session ends, not when a socket closes) and also computes input saliency.
On CUDA the saliency pass runs with cuDNN disabled, because cuDNN's LSTM backward only works in training mode (P4-7).
Saliency runs at most every `SALIENCY_INTERVAL_SECONDS` (1 s) per session; other predictions are a forward pass under
`torch.inference_mode` and reuse the last top features. torch uses `INFERENCE_THREADS` (2) threads (FIX_PLAN P7-13).

The served checkpoint (fold 5, the latest fold) was retrained on the corrected CSV on a GPU (December 2026). Validation
accuracy is 61.31% against a 57.82% always-Neutral baseline, with macro-F1 0.481. It predicts Neutral 77% of the time, so its
output is a weak signal. Across all five walk-forward folds it beats the baseline by 0.8–7 points. Details and
caveats: [`ml/README.md`](../../ml/README.md).

**Train:**
```bash
cd ml/src
python train.py                          # all 5 folds: <=1 h on a GPU, ~5.2 h on CPU; serves the latest fold
python train.py --folds 5 --threads 12   # fold 5 only (served), ~20 min GPU / 1-1.7 h CPU
python save_scaler.py --fold 5 --check   # confirm the scaler matches the data and fold
```

---

## Frontend — `frontend/`

React 19, Vite 7 and React Router 7, with charts from `plotly.js` (via `react-plotly.js`) and `lightweight-charts`. Styling is plain CSS in
`src/styles/` with inline styles (no Tailwind).

| Route | Page | Talks to |
|---|---|---|
| `/auth` | `Auth.jsx`: login and register | `/auth/*` |
| `/` | `Home.jsx`: landing page | — |
| `/dashboard` | `Dashboard.jsx` + `layout/DashboardLayout.jsx`: order book, heatmap, features, anomalies, replay controls, mode switch | WS, `/mode`, `/replay/*` |
| `/market-predict` | `MarketPredict.jsx`: DeepLOB predictions on a CSV replay (session `model-test-<random>`) | WS, `/replay/*`, `/strategy/*`, `/metrics` |
| `/strategy-arena` | `StrategyArena.jsx`: strategy parameters and profiles | WS, `/strategy/*` |
| `/surveillance` | `SurveillanceDashboard.jsx`: spoofing risk, custom alert rules | WS, `/alerts/*` |
| `/lab` | `MicrostructureLab.jsx`: indicator correlation matrix | WS, `/lab/correlations` |
| `/reports` | `Reports.jsx`: trade reports | `/reports*` |

`/auth` and `/` are public. Every other route is wrapped in `ProtectedRoute`. `contexts/AuthContext.jsx` holds the user and one `sessionId`
per browser, which every page except MarketPredict shares. The backend accepts several sockets per session and sends to all of them;
closing one page's socket doesn't affect the others (FIX_PLAN P4-1).

**Configuration:** `VITE_BACKEND_HTTP` (default `http://localhost:8000`) and optionally `VITE_BACKEND_WS`. Each page reads
these itself; `src/config/environment.js` exists but nothing imports it (P7-2).

```bash
cd frontend
npm install
npm run dev      # http://localhost:5173
npm run build    # dist/: pages are lazy-loaded; Plotly (~4.9 MB) is its own chunk, loaded only by charting pages
```
