# Archive

Historical write-ups from the project's development (2026-01 to 2026-07), kept for context. **They're not maintained:**
paths, file names, counts and claims in them may be out of date. The current documentation starts at [../README.md](../README.md).

Paths in these files refer to the old layout:

| Old path | Current path |
|---|---|
| `backend/main.py` (monolith) | `backend/app/` package (`main.py` is now a shim) |
| `backend/analytics_core.py` | `backend/app/services/analytics/core.py` |
| `backend/session_replay.py` | `backend/app/services/sessions.py` |
| `backend/inference_service.py` | `backend/app/services/inference.py` |
| `backend/strategy_service.py` | `backend/app/services/strategy.py` |
| `backend/db.py`, `backend/utils/` | `backend/app/core/` |
| `market-microstructure/` | `frontend/` |
| `model_building/` | `ml/` |
| `cpp_engine/proto/`, `market_ingestor/proto/` | `proto/` |
| `init_database.*` | `scripts/init_database.*` |
| `l2_clean.csv` | `data/l2_clean.csv` |

| File | What it was |
|---|---|
| `INDEX_original.md` | The old `docs/README.md` index |
| `README_v2.0_2026-01.md` | The previous top-level README (includes the AWS deployment section) |
| `1_Project-Status.md` … `12_POW.md` | Numbered setup, feature and troubleshooting notes |
| `Complete_ProofOfWork.md` | Long-form technical write-up |
| `optimizations/` | Multi-user, session-architecture and memory analyses |
| `audits/001_critical_flaws_initial_audit.md` | Security audit from 2026-07-04 (those 10 issues were fixed) |
| `arch.txt` | Early architecture notes |
