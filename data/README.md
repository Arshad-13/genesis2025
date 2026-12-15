# data/

Local datasets. Git ignores everything here except this file.

| File | Size | Source |
|---|---|---|
| `l2_clean.csv` | ~1.17 GB, 3,730,871 rows | BTC/USDT L2 order book, 10 levels per side. Get it from the team's shared storage, or rebuild it with `backend/scripts/data/prepare_csv.py` |

⚠️ The CSV header doesn't match the row layout (rows are interleaved per level), and the `ts` values are wrong.
Read [docs/reference/data-model.md](../docs/reference/data-model.md) and [docs/FIX_PLAN.md](../docs/FIX_PLAN.md) Phase 1 before using it.

Consumers find the file here by default. Override with `CSV_PATH` (DB init scripts), `REPLAY_CSV_PATH` (backend) or
`GENESIS_DATASET` (ML training). See [docs/guides/data.md](../docs/guides/data.md).
