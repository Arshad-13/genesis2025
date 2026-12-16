"""Filesystem locations for the ML pipeline, resolved relative to this file.

Override with environment variables:
  GENESIS_DATASET   path to the L2 CSV        (default: <repo>/data/l2_clean.csv)
  GENESIS_CKPT_DIR  checkpoint output folder  (default: <repo>/ml/checkpoints)
"""
import os

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
ML_DIR = os.path.dirname(_SRC_DIR)
REPO_ROOT = os.path.dirname(ML_DIR)

DATASET_PATH = os.getenv("GENESIS_DATASET", os.path.join(REPO_ROOT, "data", "l2_clean.csv"))
CHECKPOINT_DIR = os.getenv("GENESIS_CKPT_DIR", os.path.join(ML_DIR, "checkpoints"))
