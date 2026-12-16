"""Walk-forward training for DeepLOB.

Protocol: 5-fold TimeSeriesSplit over windows (stride 10), focal loss (gamma=2), Adam (lr 1e-3),
batch 128, up to 20 epochs with early stopping on validation loss (patience 5).

Per fold k this writes to CHECKPOINT_DIR:
  best_deeplob_fold{k}.pth      weights from the epoch with the lowest validation loss
  scaler_params_fold{k}.json    the scaler fitted on fold k's training rows only (P5-1)
  metrics.json                  per-fold validation metrics of the saved epoch (merged across runs)
and at the end, for the served fold s (the latest fold in metrics.json unless --serve-fold is given):
  scaler_params.json            copy of scaler_params_fold{s}.json (the file inference.py loads)
  metrics.json["served"]        which fold is served and why

Usage (from ml/src):
  python train.py                      # full protocol, all 5 folds
  python train.py --folds 5            # one fold
  python train.py --folds 5 --resume   # continue a killed run from resume_state_fold5.pt
  python train.py --benchmark 60       # time 60 train + 60 val batches of fold 5, extrapolate, exit
"""
import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from sklearn.metrics import classification_report, confusion_matrix, f1_score

from data_loader import (CLASS_NAMES, DataHandler, apply_scaler, fit_scaler, fold_scaler_rows,
                         fold_splits, iterate_batches, n_batches, save_scaler_json, WINDOW_STRIDE)
from model import DeepLOB
from paths import DATASET_PATH, CHECKPOINT_DIR

METRICS_PATH = os.path.join(CHECKPOINT_DIR, "metrics.json")


class FocalLoss(nn.Module):
    def __init__(self, alpha=1, gamma=2, reduction='mean'):
        super(FocalLoss, self).__init__()
        self.alpha = alpha
        self.gamma = gamma
        self.reduction = reduction

    def forward(self, inputs, targets):
        ce_loss = nn.CrossEntropyLoss(reduction='none')(inputs, targets)
        pt = torch.exp(-ce_loss)
        loss = self.alpha * (1 - pt) ** self.gamma * ce_loss

        if self.reduction == 'mean':
            return loss.mean()
        return loss.sum()


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def get_device():
    if torch.cuda.is_available():
        log(f"GPU: {torch.cuda.get_device_name(0)}")
        return torch.device('cuda')
    log(f"No GPU, training on CPU ({torch.get_num_threads()} threads)")
    return torch.device('cpu')


def class_counts(y):
    c = np.bincount(np.asarray(y), minlength=3)
    return {name: int(n) for name, n in zip(CLASS_NAMES, c)}


def class_fractions(counts):
    total = sum(counts.values())
    return {k: round(v / total, 4) for k, v in counts.items()}


def classification_metrics(y_true, y_pred):
    rep = classification_report(y_true, y_pred, labels=[0, 1, 2], target_names=CLASS_NAMES,
                                output_dict=True, zero_division=0)
    per_class = {n: {"precision": round(rep[n]["precision"], 4), "recall": round(rep[n]["recall"], 4),
                     "f1": round(rep[n]["f1-score"], 4), "support": int(rep[n]["support"])}
                 for n in CLASS_NAMES}
    pred_counts = class_counts(y_pred)
    return {
        "accuracy": round(float(np.mean(np.asarray(y_true) == np.asarray(y_pred))), 4),
        "macro_f1": round(float(f1_score(y_true, y_pred, labels=[0, 1, 2], average='macro', zero_division=0)), 4),
        "per_class": per_class,
        "confusion_matrix": confusion_matrix(y_true, y_pred, labels=[0, 1, 2]).tolist(),
        "prediction_distribution": class_fractions(pred_counts),
    }


def run_epoch(model, feats, ends, labels, criterion, device, batch_size, optimizer=None,
              generator=None, max_batches=None):
    """One pass. Trains if optimizer is given; returns (avg_loss, y_true, y_pred, n_batches_run)."""
    train = optimizer is not None
    model.train(train)
    total_loss, nb = 0.0, 0
    y_true, y_pred = [], []
    ctx = torch.enable_grad() if train else torch.no_grad()
    with ctx:
        for X, y in iterate_batches(feats, ends, labels, batch_size, shuffle=train,
                                    generator=generator, max_batches=max_batches):
            X, y = X.to(device), y.to(device)
            if train:
                optimizer.zero_grad()
            out = model(X)
            loss = criterion(out, y)
            if train:
                loss.backward()
                optimizer.step()
            total_loss += loss.item()
            nb += 1
            y_true.append(y.cpu().numpy())
            y_pred.append(out.argmax(1).cpu().numpy())
    return total_loss / max(nb, 1), np.concatenate(y_true), np.concatenate(y_pred), nb


def load_metrics():
    if os.path.exists(METRICS_PATH):
        with open(METRICS_PATH) as f:
            return json.load(f)
    return {"folds": {}}


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def choose_served_fold(metrics, forced=None):
    folds = metrics.get("folds", {})
    if forced is not None:
        if str(forced) not in folds:
            raise SystemExit(f"--serve-fold {forced}: no metrics for that fold")
        return int(forced), "forced by --serve-fold"
    # The latest fold, not the best-scoring one (FIX_PLAN P5-2): each fold is validated on a different
    # period, so comparing their scores mostly compares market periods. The latest fold trains on the
    # most data, including every earlier validation block, and its validation block is the most recent.
    latest = max(folds, key=int)
    return int(latest), "latest fold: most training data and the most recent validation period"


def benchmark(args, device, features, labels, ends, folds):
    """Time a subset of fold 5 batches and extrapolate the full protocol (no early stopping)."""
    torch.manual_seed(args.seed)
    k, tr, va = folds[-1]
    lo, hi = fold_scaler_rows(ends, tr)
    mean, std = fit_scaler(features[lo:hi])
    feats = torch.from_numpy(apply_scaler(features, mean, std))
    model = DeepLOB(y_len=3).to(device)
    optimizer = optim.Adam(model.parameters(), lr=args.lr)
    criterion = FocalLoss(gamma=2)
    nb = args.benchmark
    # warm-up
    run_epoch(model, feats, ends[tr], labels, criterion, device, args.batch_size, optimizer, max_batches=3)
    t0 = time.perf_counter()
    run_epoch(model, feats, ends[tr], labels, criterion, device, args.batch_size, optimizer, max_batches=nb)
    t_train = (time.perf_counter() - t0) / nb
    t0 = time.perf_counter()
    run_epoch(model, feats, ends[va], labels, criterion, device, args.batch_size, max_batches=nb)
    t_val = (time.perf_counter() - t0) / nb

    def epoch_s(n_tr, n_va):
        return n_batches(n_tr, args.batch_size) * t_train + n_batches(n_va, args.batch_size) * t_val

    per_fold = {fk: epoch_s(len(ftr), len(fva)) for fk, ftr, fva in folds}
    out = {
        "threads": torch.get_num_threads(),
        "sec_per_train_batch": round(t_train, 4),
        "sec_per_val_batch": round(t_val, 4),
        "epoch_minutes_per_fold": {fk: round(s / 60, 1) for fk, s in per_fold.items()},
        "full_protocol_hours_max_epochs": round(sum(per_fold.values()) * args.epochs / 3600, 2),
        "fold5_hours_max_epochs": round(per_fold[k] * args.epochs / 3600, 2),
        "epochs": args.epochs,
    }
    print(json.dumps(out, indent=1))


def train_fold(args, device, features, labels, ends, ts, k, tr, va, metrics):
    log(f"=== Fold {k}: {len(tr)} train / {len(va)} val windows ===")
    torch.manual_seed(args.seed + k)
    gen = torch.Generator().manual_seed(args.seed + k)

    # P5-1: fit the scaler on the rows this fold's training windows read, nothing later.
    lo, hi = fold_scaler_rows(ends, tr)
    mean, std = fit_scaler(features[lo:hi])
    feats = torch.from_numpy(apply_scaler(features, mean, std))
    period = {
        "train_rows": [lo, hi],
        "train_ts": [str(ts[lo]), str(ts[hi - 1])],
        "val_rows": [int(ends[va[0]]) - 100, int(ends[va[-1]]) + 10],
        "val_ts": [str(ts[int(ends[va[0]]) - 100]), str(ts[int(ends[va[-1]]) + 10])],
    }
    scaler_path = os.path.join(CHECKPOINT_DIR, f"scaler_params_fold{k}.json")
    save_scaler_json(scaler_path, mean, std, fold=k, fit_rows=[lo, hi], fit_ts=period["train_ts"],
                     dataset=os.path.basename(DATASET_PATH))
    log(f"Scaler fitted on rows [{lo}, {hi}) -> {scaler_path}")

    model = DeepLOB(y_len=3).to(device)
    optimizer = optim.Adam(model.parameters(), lr=args.lr)
    criterion = FocalLoss(gamma=2)
    ckpt_path = os.path.join(CHECKPOINT_DIR, f"best_deeplob_fold{k}.pth")

    best_val_loss, trigger, best = float('inf'), 0, None
    history = []
    start_epoch, prior_minutes = 1, 0.0
    # Full training state after every epoch, so a killed run continues exactly where it stopped (--resume).
    resume_path = os.path.join(CHECKPOINT_DIR, f"resume_state_fold{k}.pt")
    if args.resume and os.path.exists(resume_path):
        st = torch.load(resume_path, map_location=device, weights_only=False)
        model.load_state_dict(st["model"])
        optimizer.load_state_dict(st["optimizer"])
        gen.set_state(st["generator"])
        torch.set_rng_state(st["torch_rng"])
        best_val_loss, trigger, best, history = st["best_val_loss"], st["trigger"], st["best"], st["history"]
        start_epoch, prior_minutes = st["epoch"] + 1, st["minutes"]
        log(f"Resumed fold {k} after epoch {st['epoch']} (best epoch so far {best['epoch']})")
    stopped_early = bool(history) and trigger >= args.patience
    t_fold = time.perf_counter()
    for epoch in range(start_epoch, args.epochs + 1):
        if stopped_early:
            break
        t0 = time.perf_counter()
        tr_loss, ytr, ptr, _ = run_epoch(model, feats, ends[tr], labels, criterion, device,
                                         args.batch_size, optimizer, generator=gen, max_batches=args.max_batches)
        va_loss, yva, pva, _ = run_epoch(model, feats, ends[va], labels, criterion, device,
                                         args.batch_size, max_batches=args.max_batches)
        tr_acc = float(np.mean(ytr == ptr))
        va_m = classification_metrics(yva, pva)
        dt = time.perf_counter() - t0
        history.append({"epoch": epoch, "train_loss": round(tr_loss, 5), "train_acc": round(tr_acc, 4),
                        "val_loss": round(va_loss, 5), "val_acc": va_m["accuracy"],
                        "val_macro_f1": va_m["macro_f1"], "seconds": round(dt, 1)})
        log(f"Fold {k} epoch {epoch}/{args.epochs} | train loss {tr_loss:.4f} acc {tr_acc:.2%} | "
            f"val loss {va_loss:.4f} acc {va_m['accuracy']:.2%} macro-F1 {va_m['macro_f1']:.4f} | {dt/60:.1f} min")

        if va_loss < best_val_loss:
            best_val_loss, trigger = va_loss, 0
            torch.save(model.state_dict(), ckpt_path)
            best = {"epoch": epoch, "val_loss": round(va_loss, 5), **va_m}
        else:
            trigger += 1
            stopped_early = trigger >= args.patience
        torch.save({"epoch": epoch, "model": model.state_dict(), "optimizer": optimizer.state_dict(),
                    "generator": gen.get_state(), "torch_rng": torch.get_rng_state(),
                    "best_val_loss": best_val_loss, "trigger": trigger, "best": best, "history": history,
                    "minutes": prior_minutes + (time.perf_counter() - t_fold) / 60}, resume_path + ".tmp")
        os.replace(resume_path + ".tmp", resume_path)
        if stopped_early:
            log(f"Early stopping at epoch {epoch}")
            break

    yva_full = labels[ends[va]]
    metrics["folds"][str(k)] = {
        "checkpoint": os.path.basename(ckpt_path),
        "scaler": os.path.basename(scaler_path),
        "n_train": int(len(tr)), "n_val": int(len(va)),
        "period": period,
        "train_class_balance": class_fractions(class_counts(labels[ends[tr]])),
        "val_class_balance": class_fractions(class_counts(yva_full)),
        "val_majority_baseline_acc": round(float(np.bincount(yva_full, minlength=3).max() / len(yva_full)), 4),
        "epochs_run": len(history),
        "best_epoch": best["epoch"],
        "val": best,
        "history": history,
        "train_minutes": round(prior_minutes + (time.perf_counter() - t_fold) / 60, 1),
        "max_batches": args.max_batches,
    }
    write_json(METRICS_PATH, metrics)
    if os.path.exists(resume_path):
        os.remove(resume_path)
    log(f"Fold {k} done: best epoch {best['epoch']}, val acc {best['accuracy']:.2%}, macro-F1 {best['macro_f1']:.4f}")
    cm = np.array(best["confusion_matrix"])
    print(f"Best-epoch confusion matrix (rows true Down/Neutral/Up, cols predicted):\n{cm}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--folds", default="all", help="'all' or comma-separated fold numbers (1-5)")
    p.add_argument("--epochs", type=int, default=20)
    p.add_argument("--batch-size", type=int, default=128)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--patience", type=int, default=5)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--threads", type=int, default=None,
                   help="torch CPU threads (default: torch's choice; 12 was fastest on a 24-core CPU)")
    p.add_argument("--max-batches", type=int, default=None, help="cap batches per pass (smoke tests only)")
    p.add_argument("--nrows", type=int, default=None, help="read only the first N rows (smoke tests only)")
    p.add_argument("--resume", action="store_true",
                   help="continue a fold from resume_state_fold{k}.pt (written after every epoch)")
    p.add_argument("--serve-fold", type=int, default=None, help="force the served fold instead of the latest one")
    p.add_argument("--benchmark", type=int, default=None, metavar="N",
                   help="time N train and N val batches of fold 5, print the extrapolation and exit")
    args = p.parse_args()

    if args.threads:
        torch.set_num_threads(args.threads)
    os.makedirs(CHECKPOINT_DIR, exist_ok=True)
    device = get_device()

    handler = DataHandler(DATASET_PATH)
    features, mid_prices, ts = handler.load_data(nrows=args.nrows, with_ts=True)
    log("Generating labels with Dynamic Triple Barrier Method...")
    labels, valid_mask = handler.labeler.get_labels(mid_prices)
    ends = handler.window_end_indices(valid_mask, stride=WINDOW_STRIDE)
    log(f"{len(features)} rows -> {len(ends)} windows (stride {WINDOW_STRIDE}); "
        f"class balance {class_fractions(class_counts(labels[ends]))}")
    folds = fold_splits(len(ends))

    if args.benchmark:
        benchmark(args, device, features, labels, ends, folds)
        return

    wanted = {f[0] for f in folds} if args.folds == "all" else {int(x) for x in args.folds.split(",")}
    metrics = load_metrics()
    metrics.update({
        "dataset": os.path.basename(DATASET_PATH),
        "dataset_rows": int(len(features)),
        "n_windows": int(len(ends)),
        "protocol": {
            "cv": f"TimeSeriesSplit(n_splits={len(folds)}) over windows", "window": 100, "stride": WINDOW_STRIDE,
            "label": "triple barrier, horizon 10, threshold = 1 sigma of 1-step returns over 100 rows",
            "scaler": "z-score fitted per fold on that fold's training rows only",
            "loss": "focal (gamma=2)", "optimizer": f"Adam lr={args.lr}", "batch_size": args.batch_size,
            "max_epochs": args.epochs, "early_stopping": f"val loss, patience {args.patience}",
            "checkpoint": "epoch with lowest val loss; metrics below are for that epoch", "seed": args.seed,
            "device": str(device), "torch_threads": torch.get_num_threads(),
        },
    })
    for k, tr, va in folds:
        if k in wanted:
            train_fold(args, device, features, labels, ends, ts, k, tr, va, metrics)

    served, reason = choose_served_fold(metrics, args.serve_fold)
    shutil.copyfile(os.path.join(CHECKPOINT_DIR, f"scaler_params_fold{served}.json"),
                    os.path.join(CHECKPOINT_DIR, "scaler_params.json"))
    metrics["served"] = {"fold": served, "checkpoint": f"best_deeplob_fold{served}.pth",
                         "scaler": "scaler_params.json (copy of " f"scaler_params_fold{served}.json)",
                         "reason": reason,
                         "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    write_json(METRICS_PATH, metrics)
    log(f"Served fold: {served} ({reason}). scaler_params.json = scaler_params_fold{served}.json")
    log("Training complete.")


if __name__ == '__main__':
    sys.exit(main())
