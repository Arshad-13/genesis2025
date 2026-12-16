"""Data pipeline for DeepLOB: CSV -> raw features, labels, walk-forward folds, per-fold scaling, windows.

Leakage rules (FIX_PLAN P5-1):
  * `load_data` returns RAW (unscaled) features. Nothing is fitted on the whole dataset.
  * For each walk-forward fold the scaler is fitted only on the rows that the fold's training
    windows read (`fold_scaler_rows`) and then applied to that fold's training and validation data.
  * The scaler that is saved next to `best_deeplob_fold{k}.pth` is exactly that fold's scaler.

Windows are not materialised (373k x 100 x 40 floats would need ~6 GB as float32). A sample is
identified by its window end index `i`: input rows `[i - sequence_length, i)`, label `labels[i]`.
`iterate_batches` gathers the windows for one batch at a time.
"""
import json
import os

import numpy as np
import pandas as pd
import torch
from sklearn.model_selection import TimeSeriesSplit

from paths import DATASET_PATH

# Model input order: [bid_price_i, bid_volume_i, ask_price_i, ask_volume_i] for i = 1..10.
# backend/app/services/inference.py::_extract_features builds the same order from live snapshots.
FEATURE_COLS = []
for _i in range(1, 11):
    FEATURE_COLS.extend([f'bid_price_{_i}', f'bid_volume_{_i}', f'ask_price_{_i}', f'ask_volume_{_i}'])

CLASS_NAMES = ['Down', 'Neutral', 'Up']
N_SPLITS = 5
WINDOW_STRIDE = 10


class DynamicLabeler:
    """
    Implements dynamic thresholding (Triple Barrier Method) to balance classes.
    """
    def __init__(self, horizon=10, vol_window=100):
        self.horizon = horizon
        self.vol_window = vol_window

    def get_labels(self, mid_prices):
        """
        Generate labels:
        2 (Up), 0 (Down), 1 (Neutral)

        Uses raw mid prices only (scale-free returns), so labels do not depend on the scaler.
        """
        mid_prices = pd.Series(mid_prices).copy()

        # Calculate future returns
        future_returns = mid_prices.shift(-self.horizon) / mid_prices - 1

        # Calculate rolling return volatility (backward-looking)
        returns = mid_prices.pct_change()
        volatility = returns.rolling(window=self.vol_window).std()

        # Dynamic threshold (1 std dev)
        thresholds = volatility

        labels = np.ones(len(mid_prices), dtype=int)  # Default to 1 (Neutral)
        labels[future_returns > thresholds] = 2  # Up
        labels[future_returns < -thresholds] = 0  # Down

        # Mask requires valid volatility AND valid future return
        valid_indices = (~np.isnan(volatility) & ~np.isnan(future_returns)).to_numpy()

        return labels, valid_indices


def fit_scaler(features):
    """Mean/std per feature column. Zero std is replaced by 1 (same rule as inference.py)."""
    mean = features.mean(axis=0, dtype=np.float64)
    std = features.std(axis=0, dtype=np.float64)
    std[std == 0] = 1.0
    return mean, std


def apply_scaler(features, mean, std):
    """Z-score features and return float32 (what the model consumes)."""
    return ((features - mean) / std).astype(np.float32)


def scaler_to_dict(mean, std, **meta):
    """Format read by backend/app/services/inference.py: it uses only the 'mean' and 'std' keys."""
    out = {"mean": [float(v) for v in mean], "std": [float(v) for v in std]}
    out["feature_order"] = list(FEATURE_COLS)
    out.update(meta)
    return out


def save_scaler_json(path, mean, std, **meta):
    with open(path, "w") as f:
        json.dump(scaler_to_dict(mean, std, **meta), f, indent=1)


class DataHandler:
    def __init__(self, file_path=DATASET_PATH, sequence_length=100, horizon=10):
        self.file_path = file_path
        self.sequence_length = sequence_length
        self.horizon = horizon
        self.labeler = DynamicLabeler(horizon=horizon)

    def load_data(self, nrows=None, with_ts=False):
        """Return RAW features (n_rows, 40) float64 in FEATURE_COLS order and mid prices.

        No scaling here: fit the scaler per fold with `fit_scaler` on training rows only.
        """
        print(f"Loading data from {self.file_path}...")
        usecols = FEATURE_COLS + (['ts'] if with_ts else [])
        df = pd.read_csv(self.file_path, nrows=nrows, usecols=usecols)

        features = df[FEATURE_COLS].to_numpy(dtype=np.float64)
        mid_prices = ((df['bid_price_1'] + df['ask_price_1']) / 2).to_numpy()
        if with_ts:
            return features, mid_prices, df['ts'].to_numpy()
        return features, mid_prices

    def window_end_indices(self, valid_mask, stride=WINDOW_STRIDE):
        """End indices i of all usable windows; window = rows [i - seq_len, i), label = labels[i]."""
        start_idx = max(self.sequence_length, self.labeler.vol_window)
        end_idx = len(valid_mask) - self.horizon  # ensure label exists
        idx = np.arange(start_idx, end_idx, stride)
        return idx[valid_mask[idx]]

    def prepare_windows(self, features, labels, valid_mask, stride=1):
        """Materialise windows (N, 1, 100, 40). Only for small subsets (tests, debugging)."""
        ends = self.window_end_indices(valid_mask, stride)
        offsets = np.arange(-self.sequence_length, 0)
        X = features[ends[:, None] + offsets[None, :]]
        return X.reshape(len(ends), 1, self.sequence_length, features.shape[1]), labels[ends]


def fold_splits(n_samples, n_splits=N_SPLITS):
    """Walk-forward splits over sample (window) order. Fold numbers start at 1."""
    tscv = TimeSeriesSplit(n_splits=n_splits)
    return [(k + 1, tr, va) for k, (tr, va) in enumerate(tscv.split(np.arange(n_samples)))]


def fold_scaler_rows(ends, train_index):
    """Row range [0, stop) that the fold's training windows read: the scaler is fitted on exactly these rows."""
    return 0, int(ends[train_index[-1]])


def iterate_batches(feats, ends, labels, batch_size, shuffle, seq_len=100, generator=None, max_batches=None):
    """Yield (X, y) with X: (B, 1, seq_len, 40) float32 tensor gathered from `feats` (torch float32, scaled)."""
    order = torch.as_tensor(ends, dtype=torch.long)
    if shuffle:
        order = order[torch.randperm(len(order), generator=generator)]
    offsets = torch.arange(-seq_len, 0, dtype=torch.long)
    labels_t = torch.as_tensor(labels, dtype=torch.long)
    for b, start in enumerate(range(0, len(order), batch_size)):
        if max_batches is not None and b >= max_batches:
            break
        end_idx = order[start:start + batch_size]
        rows = end_idx[:, None] + offsets[None, :]
        X = feats[rows].unsqueeze(1)
        yield X, labels_t[end_idx]


def n_batches(n, batch_size):
    return (n + batch_size - 1) // batch_size


if __name__ == "__main__":
    handler = DataHandler(DATASET_PATH)
    features, mid_prices = handler.load_data(nrows=50000)
    labels, valid = handler.labeler.get_labels(mid_prices)
    ends = handler.window_end_indices(valid)
    folds = fold_splits(len(ends))
    k, tr, va = folds[-1]
    lo, hi = fold_scaler_rows(ends, tr)
    mean, std = fit_scaler(features[lo:hi])
    feats = torch.from_numpy(apply_scaler(features, mean, std))
    print(f"windows: {len(ends)}  fold {k}: train {len(tr)} val {len(va)}  scaler rows [{lo}, {hi})")
    X, y = next(iterate_batches(feats, ends[tr], labels, 32, shuffle=True))
    print(f"Batch X: {tuple(X.shape)}  Batch y: {tuple(y.shape)}")
