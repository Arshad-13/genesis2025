# Genesis 2025: Market Microstructure Analysis & Trading Platform

[![Python](https://img.shields.io/badge/python-3.11-blue)]()
[![React](https://img.shields.io/badge/react-19-blue)]()
[![C++](https://img.shields.io/badge/c++-17-blue)]()
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

![Homepage Preview](./assets/Homepage.png)

A market-surveillance and paper-trading platform for crypto limit order books. It replays historical level-2 data or
streams it live from Binance, computes microstructure analytics in Python and C++, detects manipulation patterns,
predicts short-term price direction with a DeepLOB network and runs four paper-trading strategies, all in a React dashboard.

- **Live demo:** [trading-hub.live](https://trading-hub.live) · **Video:** [project demo](https://drive.google.com/file/d/1w-Y3YWwkHVpC5oJTMzkrEGAKoqAre6f8/view?usp=sharing)
- **Documentation:** [docs/](docs/README.md) · **Known issues and roadmap:** [docs/FIX_PLAN.md](docs/FIX_PLAN.md)

> **Status:** the system runs end to end. The dataset and replay database were repaired on 2026-12-15, and the DeepLOB
> model was retrained on the repaired data on 2026-12-16. It is only a weak signal, not a forecast: the served fold 5
> scores 61.3% validation accuracy against 57.8% for always predicting "neutral" (macro-F1 0.481), and finds only about a
> quarter of the real moves ([ml/README.md](ml/README.md)). Other open issues are in the [fix plan](docs/FIX_PLAN.md).

## Features

- **Two data modes:** replay from TimescaleDB (or a CSV) at adjustable speed with seek and rewind, or **live** Binance spot depth (`depth20@100ms`) via a gRPC ingestor.
- **Two analytics engines:** a C++17 gRPC engine for the fast path, and a full-featured Python engine with automatic failover and manual switching.
- **Microstructure features:** OFI, OBI, microprice, VPIN, effective and realized spreads, GARCH volatility, liquidity gaps and regime classification.
- **Manipulation detection:** spoofing risk, layering, quote stuffing, momentum ignition, wash trading, iceberg orders and heavy imbalance.
- **DeepLOB prediction:** a CNN + inception + LSTM model over 100 snapshots × 40 features (up/neutral/down), with input saliency.
- **Paper trading:** momentum, mean reversion, spoofing counter-trade and market making in one portfolio, with CSV trade reports.
- **Surveillance:** user-defined threshold alerts, an anomaly feed and a correlation lab.
- **Platform:** JWT auth (httpOnly cookie), per-session replay state, rate limiting, health and metrics endpoints, Docker Compose.

## Architecture

```
Binance WS ─▶ market-ingestor (gRPC :6000) ─┐
                                            ▼
TimescaleDB :5433 ◀──▶ backend (FastAPI :8000) ◀──▶ cpp-analytics (gRPC :50051, optional)
                                            │ REST + WebSocket
                                            ▼
                                  frontend (React + Vite :5173)
```

<img src="./assets/Architecture.jpg" width="600" alt="Architecture">

Details: [docs/architecture/overview.md](docs/architecture/overview.md).

## Quick start

```bash
cp backend/.env.example backend/.env        # then set SECRET_KEY (python -c "import secrets; print(secrets.token_hex(32))")
cd backend && docker compose up -d --build  # timescaledb, cpp-analytics, market-ingestor, backend
cd .. && ./scripts/init_database.sh         # load data/l2_clean.csv (Windows: scripts/init_database.ps1)
cd frontend && npm install && npm run dev   # http://localhost:5173
```

Full instructions, local development and troubleshooting: [docs/guides/getting-started.md](docs/guides/getting-started.md).
The dataset isn't in git; see [docs/guides/data.md](docs/guides/data.md).

## Repository layout

| Path | What |
|---|---|
| [`backend/`](backend) | FastAPI service (`app/` package), tests, data scripts, Docker Compose |
| [`cpp_engine/`](cpp_engine) | C++17 gRPC analytics engine |
| [`market_ingestor/`](market_ingestor) | Binance depth stream → gRPC |
| [`frontend/`](frontend) | React 19 + Vite 7 dashboard |
| [`ml/`](ml) | DeepLOB training code and checkpoints |
| [`proto/`](proto) | gRPC contracts shared by the services |
| [`scripts/`](scripts) | Database initialisation |
| [`data/`](data) | Local datasets (git-ignored) |
| [`docs/`](docs/README.md) | Documentation |

## Tech stack

**Backend:** Python 3.11, FastAPI, asyncpg, SQLAlchemy, gRPC, PyTorch, scikit-learn, slowapi ·
**Engine:** C++17, gRPC, Protobuf, CMake ·
**Frontend:** React 19, Vite 7, React Router 7, Plotly, Lightweight Charts ·
**Data:** TimescaleDB (PostgreSQL 14) ·
**Ops:** Docker Compose. The hosted demo runs on AWS (ECS, RDS, S3, CloudWatch); see
[the archived write-up](docs/archive/README_v2.0_2026-01.md#%EF%B8%8F-cloud-deployment).

## Testing

```bash
cd backend && python -m pytest     # ~110 tests, no external services needed
```

See [docs/guides/development.md](docs/guides/development.md).

## Screenshots

<img src="./assets/Dashboard.png" width="700" alt="Dashboard">

## Acknowledgments

Binance API (market data), DeepLOB (Zhang, Zohren & Roberts, 2019), TimescaleDB, FastAPI, React.

## License

[MIT](LICENSE)
