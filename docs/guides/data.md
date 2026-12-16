# Market data

## Where it lives

`data/l2_clean.csv`: about 1.15 GB, 3,730,870 BTC/USDT level-2 snapshots from 2023-01-09 to 2023-01-20. Git ignores everything in `data/` except its README.
Its layout is described in [reference/data-model.md](../reference/data-model.md#market-dataset--datal2_cleancsv). Always read columns by name.

The file isn't in the repository. Get it from the project's shared storage, or rebuild it from the raw export with
`python backend/scripts/data/prepare_csv.py RAW.csv data/l2_clean.csv`. If you have an old copy with the 1970 timestamps, repair it:
`python backend/scripts/data/fix_dataset.py old.csv data/l2_clean.csv`.

## Who reads it

| Consumer | How | Path setting |
|---|---|---|
| `scripts/init_database.{sh,ps1}` | `docker cp` + `COPY` into `l2_orderbook` | `CSV_PATH` |
| `backend/scripts/data/load_l2_data.py` | Python loader (COPY in chunks, columns by name, `--limit` for samples) | argument, default `data/l2_clean.csv` |
| `backend/scripts/data/fix_dataset.py` | Validate (`--check`) or repair a dataset file | argument |
| Backend CSV replay (MarketPredict) | Streams rows directly | `REPLAY_CSV_PATH` |
| `ml/src/*` | Training and evaluation | `GENESIS_DATASET` |

## Loading TimescaleDB

```bash
cd backend && docker compose up -d timescaledb && cd ..
./scripts/init_database.sh                     # or scripts/init_database.ps1 on Windows
```

This creates the `l2_orderbook` hypertable, copies the CSV in (columns matched by the file's header) and adds the time index.
It takes about 1.5 minutes. Without Docker, use `python backend/scripts/data/load_l2_data.py` (reads `DB_*` from `backend/.env`).

Check what's loaded:
```bash
docker exec -it timescaledb psql -U postgres -d trading_hub -c "SELECT COUNT(*), MIN(ts), MAX(ts) FROM l2_orderbook;"
python backend/scripts/status.py
```

## Using a different dataset

Point the consumers at it: `CSV_PATH=... ./scripts/init_database.sh`, `REPLAY_CSV_PATH=...` for the backend and
`GENESIS_DATASET=...` for training. It must have the same 41 named columns (any order); check it with `fix_dataset.py --check`.
