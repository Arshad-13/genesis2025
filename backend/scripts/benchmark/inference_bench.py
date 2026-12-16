"""Time one DeepLOB prediction: forward only vs forward + saliency backward, at several torch thread counts.

    python scripts/benchmark/inference_bench.py [--threads 1,2,4,8,0] [--iters 200]
    (in Docker: docker cp this file genesis-backend:/tmp/ && docker exec genesis-backend python /tmp/inference_bench.py)

0 means torch's default thread count. Uses the served checkpoint and a real 100-snapshot window.
"""
import argparse
import os
import statistics as st
import sys
import time
from pathlib import Path

for base in (*Path(__file__).resolve().parents, Path("/app")):
    if (base / "app" / "services").is_dir():
        sys.path.insert(0, str(base))
        break
os.environ.setdefault("DATABASE_URL", "")

import numpy as np  # noqa: E402
import torch  # noqa: E402

from app.services.inference import ModelInference, _saliency_backend  # noqa: E402


def window(inf):
    rng = np.random.default_rng(0)
    rows = inf.mean + rng.normal(size=(100, 40)) * inf.std  # plausible raw features
    return torch.FloatTensor((rows - inf.mean) / np.where(inf.std == 0, 1.0, inf.std)).reshape(1, 1, 100, 40)


def forward_only(model, x):
    with torch.inference_mode():
        return torch.softmax(model(x), dim=1)


def with_saliency(model, x, device):
    with torch.enable_grad(), _saliency_backend(device):
        xg = x.clone().detach().requires_grad_(True)
        p = torch.softmax(model(xg), dim=1)
        model.zero_grad()
        p[0, int(torch.argmax(p[0]))].backward()
        return p.detach(), xg.grad


def timeit(fn, iters):
    for _ in range(10):
        fn()
    ts = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t0) * 1000)
    ts.sort()
    return st.mean(ts), ts[len(ts) // 2]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", default="1,2,4,8,0")
    ap.add_argument("--iters", type=int, default=200)
    args = ap.parse_args()
    inf = ModelInference()
    model, device = inf.model, inf.device
    x = window(inf).to(device)
    default_threads = torch.get_num_threads()
    print(f"device {device}, torch {torch.__version__}, default threads {default_threads}, os.cpu_count {os.cpu_count()}")
    ref = forward_only(model, x)
    for n in [int(v) for v in args.threads.split(",")]:
        torch.set_num_threads(n or default_threads)
        f_mean, f_p50 = timeit(lambda: forward_only(model, x), args.iters)
        s_mean, s_p50 = timeit(lambda: with_saliency(model, x, device), args.iters)
        drift = float((forward_only(model, x) - ref).abs().max())
        print(f"threads {torch.get_num_threads():3d}: forward {f_mean:6.2f} ms (p50 {f_p50:6.2f})   "
              f"forward+saliency {s_mean:6.2f} ms (p50 {s_p50:6.2f})   max prob drift {drift:.1e}")


if __name__ == "__main__":
    main()
