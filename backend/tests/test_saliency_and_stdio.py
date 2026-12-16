"""Saliency with cuDNN disabled on CUDA (P4-7) and UTF-8 stdio on a cp1252 console (P4-8)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import torch

from app.services.inference import ModelInference, _saliency_backend

BACKEND_DIR = Path(__file__).resolve().parent.parent


def test_saliency_backend_disables_cudnn_only_for_cuda():
    original = torch.backends.cudnn.enabled
    try:
        torch.backends.cudnn.enabled = True
        with _saliency_backend(torch.device("cuda")):
            assert torch.backends.cudnn.enabled is False
        assert torch.backends.cudnn.enabled is True          # restored

        with pytest.raises(RuntimeError):
            with _saliency_backend(torch.device("cuda")):
                raise RuntimeError("backward failed")
        assert torch.backends.cudnn.enabled is True          # restored on error too

        with _saliency_backend(torch.device("cpu")):
            assert torch.backends.cudnn.enabled is True      # CPU: untouched
    finally:
        torch.backends.cudnn.enabled = original


def _snapshot(i):
    mid = 100.0 + (i % 7) * 0.01
    return {
        "bids": [[mid - 0.01 * (k + 1), 1.0 + k + (i % 3)] for k in range(10)],
        "asks": [[mid + 0.01 * (k + 1), 1.5 + k + (i % 5)] for k in range(10)],
    }


@pytest.fixture(scope="module")
def inference():
    inf = ModelInference()
    if inf.model is None:
        pytest.skip("DeepLOB checkpoint or model source not available")
    return inf


def test_cpu_predict_returns_saliency(inference):
    sid = "saliency-cpu"
    try:
        result = None
        for i in range(100):
            result = inference.predict(sid, _snapshot(i))
        assert result is not None
        assert abs(result["up"] + result["neutral"] + result["down"] - 1.0) < 1e-4
        assert len(result["top_features"]) == 5
        assert all(f["weight"] >= 0 for f in result["top_features"])
    finally:
        inference.cleanup_session(sid)


def test_cpu_predict_batch_returns_saliency(inference):
    sids = ["saliency-batch-a", "saliency-batch-b"]
    try:
        out = {}
        for i in range(100):
            out = inference.predict_batch({sid: _snapshot(i + n) for n, sid in enumerate(sids)})
        assert set(out) == set(sids)
        for sid in sids:
            assert len(out[sid]["top_features"]) == 5
    finally:
        for sid in sids:
            inference.cleanup_session(sid)


@pytest.mark.parametrize("args", [["-X", "utf8=0"], []])
def test_app_import_survives_cp1252_console(args):
    """Importing the app prints and logs emoji; on a cp1252 stream that used to crash."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    env.update(TEST_AUTH_BYPASS="true", DATABASE_URL="", SECRET_KEY="0123456789abcdef0123456789abcdef")
    if not args:
        env["PYTHONIOENCODING"] = "cp1252"
    code = "import app.main, sys; print('\\u2705 import ok', sys.stdout.encoding)"
    proc = subprocess.run(
        [sys.executable, *args, "-c", code],
        cwd=BACKEND_DIR, env=env, capture_output=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[-2000:]
    assert b"UnicodeEncodeError" not in proc.stderr
    assert "✅ import ok utf-8" in proc.stdout.decode("utf-8")


def test_saliency_is_throttled_and_probabilities_match(inference):
    """FIX_PLAN P7-13: saliency at most once per interval; the forward-only path gives the same probabilities (to 1e-6)."""
    sid = "saliency-throttle"
    old_rate, old_interval = inference.min_inference_interval, inference.saliency_interval
    inference.min_inference_interval = 0.0
    try:
        inference.saliency_interval = 3600.0
        for i in range(99):
            assert inference.predict(sid, _snapshot(i)) is None
        first = inference.predict(sid, _snapshot(99))  # computes saliency
        assert len(first["top_features"]) == 5
        saliency_time = inference.last_saliency_time[sid]

        second = inference.predict(sid, _snapshot(99))  # within the interval: forward pass only
        window = list(inference.session_buffers[sid])  # the window `second` was computed on
        assert second["top_features"] == first["top_features"]
        assert inference.last_saliency_time[sid] == saliency_time

        # Same window through the saliency path must give the same probabilities
        inference.session_buffers[sid].clear()
        inference.session_buffers[sid].extend(window[:-1])
        inference.saliency_interval = 0.0
        third = inference.predict(sid, _snapshot(99))
        assert inference.last_saliency_time[sid] > saliency_time
        for k in ("down", "neutral", "up"):  # grad-enabled vs inference_mode kernels differ in the last float bits
            assert third[k] == pytest.approx(second[k], abs=1e-6)
    finally:
        inference.min_inference_interval, inference.saliency_interval = old_rate, old_interval
        inference.cleanup_session(sid)
        assert sid not in inference.last_saliency_time and sid not in inference.last_top_features
