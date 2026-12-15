# Components

The services other than the backend. For the backend, see [backend.md](backend.md).

---

## C++ analytics engine — `cpp_engine/`

A gRPC server on `0.0.0.0:50051` that implements `AnalyticsService.ProcessSnapshot` from
[`proto/analytics.proto`](../../proto/analytics.proto).

| File | Contents |
|---|---|
| `src/server.cpp` | gRPC server bootstrap |
| `src/analytics_engine.{h,cpp}` | Per-snapshot feature computation and anomaly rules |
| `CMakeLists.txt` | Build; protoc generates `analytics.pb.*` and `analytics.grpc.pb.*` into `src/` at build time |

**Outputs:** `mid_price`, `spread`, `best_bid` and `best_ask`, `q_bid` and `q_ask`, `ofi`, `obi`, `microprice`, `divergence`,
`directional_prob`, `vpin`, `regime` and `regime_label`, `spoofing_risk`, `gap_count`, `gap_severity_score`, and anomalies of type
`SPREAD_SHOCK`, `LARGE_ORDER`, `LIQUIDITY_GAP` and `HEAVY_IMBALANCE`.

**Differences from the Python engine** (FIX_PLAN P2-5 and P2-6):
- It has no advanced detectors: layering, quote stuffing, momentum ignition, wash trading and iceberg orders.
- It has no GARCH or volume volatility and no `liquidity_gaps` detail.
- OFI and OBI use L1 only, and OFI is normalised by 1000.
- OBI defaults to `20.0`.

**Build:** `docker compose build cpp-analytics` (from `backend/`). A local build needs gRPC and protobuf development packages; see the Dockerfile.

---

## Market ingestor — `market_ingestor/`

A Python gRPC server on port 6000 that implements `LiveFeedService` from [`proto/live.proto`](../../proto/live.proto):
- `StreamSnapshots(SubscribeRequest) → stream LiveSnapshot`
- `ChangeSymbol(ChangeSymbolRequest) → ChangeSymbolResponse` (called by `POST /mode` with `mode=LIVE`)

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
| `src/train.py` | 5-fold `TimeSeriesSplit`, focal loss (γ=2), Adam (lr 1e-3), 20 epochs, window stride 10; saves `best_deeplob_fold{k}.pth` |
| `src/evaluate.py`, `src/save_scaler.py`, `src/test_training.py` | Evaluation plots, scaler export, quick training smoke test |
| `src/paths.py` | Dataset and checkpoint locations (env overrides: `GENESIS_DATASET`, `GENESIS_CKPT_DIR`) |
| `checkpoints/` | `best_deeplob_fold1..5.pth`, `scaler_params.json` (mean and std for the 40 features) |

**Input contract:** a tensor of shape `(N, 1, 100, 40)`: 100 snapshots × 40 features per snapshot, ordered
`[bid_price_i, bid_volume_i, ask_price_i, ask_volume_i]` for levels i = 1..10, z-scored with `scaler_params.json`.
**Classes:** 0 = down, 1 = neutral, 2 = up.

**Serving:** `backend/app/services/inference.py` loads `best_deeplob_fold5.pth` and the scaler from the first existing entry in
`ML_DIR_CANDIDATES` (`<repo>/ml` locally, `/app/ml` in Docker). It keeps a 100-snapshot window per session (freed when the session ends, not when a socket closes) and also computes input saliency.
On CUDA the saliency pass runs with cuDNN disabled, because cuDNN's LSTM backward only works in training mode (P4-7).

> ⚠️ The current checkpoints were trained on the old mislabelled CSV (FIX_PLAN P1-4), so predictions are not meaningful
> until the model is retrained on the corrected file.

**Train:**
```bash
cd ml/src
python train.py          # reads data/l2_clean.csv, writes ml/checkpoints/
python save_scaler.py    # writes ml/checkpoints/scaler_params.json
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
