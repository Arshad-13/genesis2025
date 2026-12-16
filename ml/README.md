# ml/ — DeepLOB training

Offline training for the 3-class price-direction model (0 down, 1 neutral, 2 up) that
`backend/app/services/inference.py` serves. Architecture and input contract:
[docs/architecture/components.md](../docs/architecture/components.md#deeplob-model--ml).

## Served model

| What the backend loads | File | Source |
|---|---|---|
| Weights | `checkpoints/best_deeplob_fold5.pth` | fold 5, epoch with the lowest validation loss |
| Scaler | `checkpoints/scaler_params.json` | copy of `checkpoints/scaler_params_fold5.json` |

The weights and the scaler are a **pair**: the scaler is fitted on the training rows of the same
fold. Never mix a checkpoint with another fold's scaler. `checkpoints/metrics.json` records which
fold is served (`served`), and why.

Validation metrics: `checkpoints/metrics.json` (summary below). Training log: `checkpoints/train_log_fold5.txt`.

Fold 5, best epoch 11 of 16 (early stopping), validation block 2023-01-18 22:51 → 2023-01-20 18:10 UTC (62,179 windows):

| Metric | Value |
|---|---|
| Accuracy | 60.84% (majority-class baseline, always "Neutral": 57.82%) |
| Macro-F1 | 0.465 |
| Validation loss (focal) | 0.3318 |

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| Down | 0.486 | 0.253 | 0.333 | 13,375 |
| Neutral | 0.643 | 0.872 | 0.740 | 35,955 |
| Up | 0.481 | 0.241 | 0.321 | 12,849 |

The model predicts "Neutral" 78% of the time (true share 58%). When it does call a direction it's right about half
the time, but it finds only about a quarter of the real moves. Treat its output as a weak signal, not a forecast.

## Protocol

- **Data:** `data/l2_clean.csv` (3,730,870 rows, 2023-01-09 → 2023-01-20 UTC, BTC/USDT, 10 levels per side).
  40 features per row in the order `[bid_price_i, bid_volume_i, ask_price_i, ask_volume_i]`, i = 1..10, read by column name.
- **Samples:** windows of 100 rows, stride 10 → 373,076 windows. A window ending at row `i` reads rows `[i-100, i)`.
- **Labels:** triple barrier on the mid price: the return from row `i` to `i+10` against ±1σ of the 1-step returns over the
  previous 100 rows. Labels use raw prices, so they don't depend on the scaler.
- **Validation:** `TimeSeriesSplit(n_splits=5)` over windows (walk-forward; fold k trains on everything before its validation block).
- **Scaling (P5-1):** a z-score fitted per fold on the rows that the fold's training windows read, and applied to that fold's
  training and validation data. Nothing is fitted on the whole dataset.
- **Training:** focal loss (γ=2), Adam (lr 1e-3), batch 128, up to 20 epochs, early stopping on validation loss (patience 5),
  seed 42. The checkpoint is the epoch with the lowest validation loss; the metrics are for that epoch.

## Commands

Run from `ml/src`. Set `GENESIS_DATASET` if the CSV isn't at `data/l2_clean.csv`.

```bash
python train.py --benchmark 60            # time 60 batches and extrapolate the full run, then exit
python train.py --folds 5 --threads 12    # train fold 5 only (what is served)
python train.py                           # full protocol, all 5 folds
python train.py --folds 5 --resume        # continue a killed run (state saved after every epoch)
python evaluate.py --fold 5               # re-score a checkpoint on its validation block
python save_scaler.py --fold 5 --check    # confirm the scaler on disk matches the data and the fold
python test_training.py                   # 5k-row smoke test
```

`train.py` writes, per fold k: `best_deeplob_fold{k}.pth`, `scaler_params_fold{k}.json` and an entry in `metrics.json`.
It then picks the served fold (the best validation macro-F1 among folds in `metrics.json`, or `--serve-fold`) and copies its
scaler to `scaler_params.json`. If that isn't fold 5, `inference.py` has to load the matching `best_deeplob_fold{k}.pth`.

**Runtime (CPU only, 24-core desktop, no CUDA):** about 0.12 s per training batch at 12 threads (12 was faster than 8, 16, 20
or 24). One epoch of fold 5 takes ~4.5 min. Upper bounds at 20 epochs: fold 5 ≈ 1.7 h, all five folds ≈ 5.2 h. Early stopping
usually ends sooner.

## Scaler file format

`scaler_params*.json` holds `mean` and `std` (40 floats each, model input order). `inference.py` reads only those two keys.
The other keys are metadata: `feature_order`, `fold`, `fit_rows` (the row range the scaler was fitted on), `fit_ts` and `dataset`.

## Caveats

- Price columns are z-scored in absolute terms. That works for replaying the 2023 dataset (BTC ≈ 17k–21k), but live BTC prices
  far outside that range give large price z-scores, and the model has never seen inputs like those.
- Fold 5 is the only fold trained on the corrected data so far. Folds 1–4 haven't been retrained, so there's no cross-fold comparison yet.
- Early stopping and checkpoint selection use the validation block, so the validation metrics are slightly optimistic. There's no separate held-out test period.
