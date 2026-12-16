# data/

Local datasets. Git ignores everything here except this file.

| File | Size | Source |
|---|---|---|
| `l2_clean.csv` | ~1.15 GB, 3,730,870 rows | BTC/USDT L2 order book, 10 levels per side, 2023-01-09 → 2023-01-20 UTC. Get it from the team's shared storage, or rebuild it with `backend/scripts/data/prepare_csv.py` |
| `l2_clean.legacy.csv` | ~1.17 GB | Optional local backup of the original, unrepaired file (mislabelled header, 1970 timestamps). Safe to delete |

Layout and history: [docs/reference/data-model.md](../docs/reference/data-model.md). Validate a copy with
`python backend/scripts/data/fix_dataset.py --check data/l2_clean.csv`.

Consumers find the file here by default. Override with `CSV_PATH` (DB init scripts), `REPLAY_CSV_PATH` (backend) or
`GENESIS_DATASET` (ML training). See [docs/guides/data.md](../docs/guides/data.md).
