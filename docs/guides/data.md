# Market data

## Where it lives

`data/l2_clean.csv`: about 1.17 GB, 3,730,871 BTC/USDT level-2 snapshots. Git ignores everything in `data/` except its README.
Before committing anything that reads the file, read the layout warning in [reference/data-model.md](../reference/data-model.md#market-dataset--datal2_cleancsv).

The file isn't in the repository. Get it from the project's shared storage, or rebuild it from the raw export with
`backend/scripts/data/prepare_csv.py`. That script currently has hard-coded `D:\` input and output paths that you must edit (P5-3).

## Who reads it

| Consumer | How | Path setting |
|---|---|---|
| `scripts/init_database.{sh,ps1}` | `docker cp` + `COPY` into `l2_orderbook` | `CSV_PATH` |
| `backend/scripts/data/load_l2_data.py` | Python loader that handles the interleaved layout correctly | `data/l2_clean.csv` |
| `backend/scripts/data/*` (others) | Sample and partial loaders, a format check | `data/l2_clean.csv` |
| Backend CSV replay (MarketPredict) | Streams rows directly | `REPLAY_CSV_PATH` |
| `ml/src/*` | Training and evaluation | `GENESIS_DATASET` |

## Loading TimescaleDB

```bash
cd backend && docker compose up -d timescaledb && cd ..
./scripts/init_database.sh                     # or scripts/init_database.ps1 on Windows
```

This creates the `l2_orderbook` hypertable, copies the CSV in and adds the time index. Until P1-1 and P1-2 are fixed, the
columns come out scrambled. For correct data today, use `backend/scripts/data/load_l2_data.py` (edit its DB URL first, P3-5).

Check what's loaded:
```bash
docker exec -it timescaledb psql -U postgres -d trading_hub -c "SELECT COUNT(*), MIN(ts), MAX(ts) FROM l2_orderbook;"
python backend/scripts/status.py
```

## Using a different dataset

Point the consumers at it: `CSV_PATH=... ./scripts/init_database.sh`, `REPLAY_CSV_PATH=...` for the backend and
`GENESIS_DATASET=...` for training. It must have the same 41 columns. Prefer a correct header with the layout
`bp1, bv1, …, ap10, av10, ts`, and fix the consumers (Phase 1) at the same time.
