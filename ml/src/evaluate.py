"""Evaluate one fold's checkpoint on that fold's validation windows, using that fold's scaler.

  python evaluate.py --fold 5
"""
import argparse
import json
import os

import numpy as np
import torch
from sklearn.metrics import classification_report, confusion_matrix

from data_loader import CLASS_NAMES, DataHandler, apply_scaler, fold_splits, iterate_batches, WINDOW_STRIDE
from model import DeepLOB
from paths import DATASET_PATH, CHECKPOINT_DIR


def evaluate_model(fold_num=5, batch_size=128):
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    print(f"Using device: {device}")

    handler = DataHandler(DATASET_PATH)
    features, mid_prices = handler.load_data()
    labels, valid_mask = handler.labeler.get_labels(mid_prices)
    ends = handler.window_end_indices(valid_mask, stride=WINDOW_STRIDE)
    va = {k: v for k, _, v in fold_splits(len(ends))}[fold_num]

    # The scaler saved with this fold's checkpoint (fitted on its training rows only).
    with open(os.path.join(CHECKPOINT_DIR, f"scaler_params_fold{fold_num}.json")) as f:
        s = json.load(f)
    feats = torch.from_numpy(apply_scaler(features, np.array(s["mean"]), np.array(s["std"])))

    model = DeepLOB(y_len=3).to(device)
    model_path = os.path.join(CHECKPOINT_DIR, f"best_deeplob_fold{fold_num}.pth")
    print(f"Loading model from {model_path}...")
    model.load_state_dict(torch.load(model_path, map_location=device, weights_only=True))
    model.eval()

    all_preds, all_targets = [], []
    with torch.no_grad():
        for X, y in iterate_batches(feats, ends[va], labels, batch_size, shuffle=False):
            all_preds.append(model(X.to(device)).argmax(1).cpu().numpy())
            all_targets.append(y.numpy())
    all_preds, all_targets = np.concatenate(all_preds), np.concatenate(all_targets)

    print("\n" + "=" * 60)
    print(f"EVALUATION REPORT (Fold {fold_num}, {len(all_targets)} validation windows)")
    print("=" * 60)
    print(classification_report(all_targets, all_preds, labels=[0, 1, 2], target_names=CLASS_NAMES, zero_division=0))
    cm = confusion_matrix(all_targets, all_preds, labels=[0, 1, 2])
    print("Confusion matrix (rows = true, cols = predicted):")
    print(cm)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--fold", type=int, default=5)
    evaluate_model(fold_num=p.parse_args().fold)
