"""Recompute (or verify) the scaler for one walk-forward fold, without training.

train.py already writes scaler_params_fold{k}.json for every fold it trains and copies the served
fold's file to scaler_params.json. This script uses the same functions (data_loader.fold_splits,
fold_scaler_rows, fit_scaler), so it reproduces those files exactly. Use it to rebuild a lost
scaler or to check that a scaler on disk matches the data and the fold.

  python save_scaler.py --fold 5            # write scaler_params_fold5.json
  python save_scaler.py --fold 5 --serve    # ... and copy it to scaler_params.json
  python save_scaler.py --fold 5 --check    # compare with the files on disk, write nothing
"""
import argparse
import json
import os
import shutil
import sys

import numpy as np

from data_loader import DataHandler, fit_scaler, fold_scaler_rows, fold_splits, save_scaler_json, WINDOW_STRIDE
from paths import DATASET_PATH, CHECKPOINT_DIR


def compute_fold_scaler(fold):
    handler = DataHandler(DATASET_PATH)
    features, mid_prices, ts = handler.load_data(with_ts=True)
    _, valid_mask = handler.labeler.get_labels(mid_prices)
    ends = handler.window_end_indices(valid_mask, stride=WINDOW_STRIDE)
    folds = {k: tr for k, tr, _ in fold_splits(len(ends))}
    lo, hi = fold_scaler_rows(ends, folds[fold])
    mean, std = fit_scaler(features[lo:hi])
    return mean, std, (lo, hi), [str(ts[lo]), str(ts[hi - 1])]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--fold", type=int, default=5)
    p.add_argument("--serve", action="store_true", help="also copy to scaler_params.json")
    p.add_argument("--check", action="store_true", help="compare with files on disk; write nothing")
    args = p.parse_args()

    mean, std, (lo, hi), fit_ts = compute_fold_scaler(args.fold)
    fold_path = os.path.join(CHECKPOINT_DIR, f"scaler_params_fold{args.fold}.json")

    if args.check:
        ok = True
        for path in (fold_path, os.path.join(CHECKPOINT_DIR, "scaler_params.json")):
            if not os.path.exists(path):
                print(f"missing: {path}")
                continue
            with open(path) as f:
                s = json.load(f)
            same = np.allclose(s["mean"], mean, rtol=0, atol=1e-9) and np.allclose(s["std"], std, rtol=0, atol=1e-9)
            print(f"{'MATCH' if same else 'DIFFERENT'}: {path} (fold {s.get('fold')}, rows {s.get('fit_rows')})")
            ok &= same or os.path.basename(path) == "scaler_params.json"
        return 0 if ok else 1

    save_scaler_json(fold_path, mean, std, fold=args.fold, fit_rows=[lo, hi], fit_ts=fit_ts,
                     dataset=os.path.basename(DATASET_PATH))
    print(f"Scaler for fold {args.fold} (rows [{lo}, {hi})) saved to {fold_path}")
    if args.serve:
        shutil.copyfile(fold_path, os.path.join(CHECKPOINT_DIR, "scaler_params.json"))
        print("Copied to scaler_params.json (the file backend/app/services/inference.py loads)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
