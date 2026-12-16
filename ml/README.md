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

Validation metrics: `checkpoints/metrics.json`. Training log: `checkpoints/train_log_allfolds.txt` (all five folds, GPU).
Only the served fold's checkpoint is in the repo; folds 1–4 were trained for the comparison below.

**Served fold 5**, best epoch 11 of 16 (early stopping), validation block 2023-01-18 22:51 → 2023-01-20 18:10 UTC (62,179 windows):

| Metric | Value |
|---|---|
| Accuracy | 61.31% (majority-class baseline, always "Neutral": 57.82%) |
| Macro-F1 | 0.481 |
| Validation loss (focal) | 0.3302 |

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| Down | 0.496 | 0.273 | 0.352 | 13,375 |
| Neutral | 0.649 | 0.862 | 0.740 | 35,955 |
| Up | 0.495 | 0.270 | 0.350 | 12,849 |

The model predicts "Neutral" 77% of the time (true share 58%). When it does call a direction it's right about half
the time, but it finds only about a quarter of the real moves. Treat its output as a weak signal, not a forecast.

**All folds (FIX_PLAN P5-2).** Each fold trains on everything before its validation block:

| Fold | Validation block (UTC, Jan 2023) | Train windows | Accuracy | Always-Neutral | Lift (pts) | Macro-F1 | Down recall | Up recall | Predicts Neutral |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 11 17:34 → 13 12:55 | 62,181 | 55.1% | 54.2% | +0.8 | 0.371 | 0.28 | 0.04 | 84% |
| 2 | 13 12:54 → 15 08:13 | 124,360 | 46.5% | 39.6% | +7.0 | 0.459 | 0.40 | 0.46 | 38% |
| 3 | 15 08:12 → 17 03:32 | 186,539 | 50.8% | 46.1% | +4.7 | 0.467 | 0.34 | 0.36 | 57% |
| 4 | 17 03:31 → 18 22:51 | 248,718 | 52.8% | 47.5% | +5.3 | 0.491 | 0.51 | 0.31 | 52% |
| 5 | 18 22:51 → 20 18:10 | 310,897 | 61.3% | 57.8% | +3.5 | 0.481 | 0.27 | 0.27 | 77% |

The model beats the always-Neutral baseline on every fold, by 4–7 points from fold 2 on; fold 1 (least data) barely does and
almost never predicts Up. The share of Neutral labels swings from 40% to 58% between blocks, and the model's behaviour swings
with it, so scores from different folds mostly compare market periods. That's why the **latest fold is served**, not the one
with the best score: it has the most training data (including every earlier validation block) and the most recent period.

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
python train.py --folds 5 --threads 12    # train fold 5 only (the served fold)
python train.py                           # full protocol, all 5 folds
python train.py --folds 5 --resume        # continue a killed run (state saved after every epoch)
python evaluate.py --fold 5               # re-score a checkpoint on its validation block
python save_scaler.py --fold 5 --check    # confirm the scaler on disk matches the data and the fold
python test_training.py                   # 5k-row smoke test
```

`train.py` writes, per fold k: `best_deeplob_fold{k}.pth`, `scaler_params_fold{k}.json` and an entry in `metrics.json`.
It then picks the served fold (the latest fold in `metrics.json`, or `--serve-fold`) and copies its
scaler to `scaler_params.json`. If that isn't fold 5, `inference.py` has to load the matching `best_deeplob_fold{k}.pth`.

**Runtime.** GPU (RTX 4060 Laptop, CUDA build of torch 2.9.1): one epoch of fold 5 takes ~1 min; all five folds ≈ 1 h at most
(the December 2026 run took 41 min with early stopping). CPU only (24 cores): ~0.12 s per batch at 12 threads (12 was faster
than 8, 16, 20 or 24), ~4.5 min per fold-5 epoch, all five folds ≈ 5.2 h at most. `train.py` uses CUDA when torch can see it.
The backend's environment has the CPU build; the GPU run used a separate venv:

```bash
python -m venv .venv-gpu
.venv-gpu/Scripts/pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cu126
.venv-gpu/Scripts/pip install numpy==2.4.0 pandas==2.3.3 scikit-learn==1.8.0 scipy==1.16.3
```

A GPU-trained checkpoint loads on CPU (the backend maps it to its device).

## Scaler file format

`scaler_params*.json` holds `mean` and `std` (40 floats each, model input order). `inference.py` reads only those two keys.
The other keys are metadata: `feature_order`, `fold`, `fit_rows` (the row range the scaler was fitted on), `fit_ts` and `dataset`.

## Caveats

- Price columns are z-scored in absolute terms. That works for replaying the 2023 dataset (BTC ≈ 17k–21k), but live BTC prices
  far outside that range give large price z-scores, and the model has never seen inputs like those.
- GPU training isn't bit-for-bit reproducible: retraining fold 5 on CPU gave accuracy 60.84% / macro-F1 0.465 on the same block.
- Early stopping and checkpoint selection use the validation block, so the validation metrics are slightly optimistic. There's no separate held-out test period.
