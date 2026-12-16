"""DeepLOB inference: per-session rolling 100-snapshot windows, prediction and saliency."""
import sys
import threading
from contextlib import contextmanager
import torch
import numpy as np
import json
from collections import deque
import logging

from app.config import INFERENCE_THREADS, ML_DIR_CANDIDATES, SALIENCY_INTERVAL_SECONDS

# The model definition lives in <ml>/src/model.py (repo: ml/, Docker image: /app/ml/).
for _ml_dir in ML_DIR_CANDIDATES:
    sys.path.append(str(_ml_dir / "src"))

try:
    from model import DeepLOB
except ImportError:
    DeepLOB = None
    logging.getLogger(__name__).warning("DeepLOB model not available — inference disabled")

logger = logging.getLogger(__name__)

FEATURE_NAMES = []
for i in range(1, 11):
    FEATURE_NAMES.extend([
        f"Bid Price L{i}",
        f"Bid Vol L{i}",
        f"Ask Price L{i}",
        f"Ask Vol L{i}"
    ])

# cuDNN's LSTM backward only works in training mode, and the model runs in eval mode, so the
# saliency pass (forward + backward) fails on CUDA with "cudnn RNN backward can only be called
# in training mode" (FIX_PLAN P4-7). nn.LSTM picks its kernel at forward time, and the recorded
# graph decides which backward runs, so cuDNN must be off for the forward as well as the backward.
# Without cuDNN, PyTorch uses its native CUDA LSTM kernels, whose backward works in eval mode.
# cudnn.enabled is process-wide, so the toggle is serialised. On CPU nothing changes.
_CUDNN_TOGGLE_LOCK = threading.Lock()


@contextmanager
def _saliency_backend(device):
    """Disable cuDNN for the duration of a saliency forward+backward on CUDA; no-op elsewhere."""
    if device.type != "cuda":
        yield
        return
    with _CUDNN_TOGGLE_LOCK:
        previous = torch.backends.cudnn.enabled
        torch.backends.cudnn.enabled = False
        try:
            yield
        finally:
            torch.backends.cudnn.enabled = previous

class ModelInference:
    def __init__(self, model_path=None, scaler_path=None):
        if model_path is None:
            for ml_dir in ML_DIR_CANDIDATES:
                candidate = ml_dir / "checkpoints" / "best_deeplob_fold5.pth"
                if candidate.exists():
                    model_path = str(candidate)
                    break
        if scaler_path is None:
            for ml_dir in ML_DIR_CANDIDATES:
                candidate = ml_dir / "checkpoints" / "scaler_params.json"
                if candidate.exists():
                    scaler_path = str(candidate)
                    break

        if model_path is None or scaler_path is None:
            logger.warning("Model or scaler not found — inference disabled")
            self.model = None
            return
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        logger.info(f"Inference Service using device: {self.device}")
        
        self.model = None
        self.mean = None
        self.std = None
        
        # Buffer storage: session_id -> deque (max 100)
        self.session_buffers = {}
        
        # Rate limiting for inference
        self.last_inference_time = {}
        self.min_inference_interval = 0.1  # 100ms between predictions (10 predictions/sec max)

        # Saliency at most every SALIENCY_INTERVAL_SECONDS per session (FIX_PLAN P7-13)
        self.saliency_interval = SALIENCY_INTERVAL_SECONDS
        self.last_saliency_time = {}
        self.last_top_features = {}

        if INFERENCE_THREADS:
            torch.set_num_threads(INFERENCE_THREADS)  # process-wide; see config.INFERENCE_THREADS
        
        self.load_resources(model_path, scaler_path)

    def load_resources(self, model_path, scaler_path):
        try:
            # Load Scaler
            with open(scaler_path, 'r') as f:
                stats = json.load(f)
                self.mean = np.array(stats['mean'])
                self.std = np.array(stats['std'])
                self._std_safe = np.where(self.std == 0, 1.0, self.std)  # avoid division by zero
            logger.info("✅ Scaler statistics loaded.")
            
            # Load Model
            self.model = DeepLOB(y_len=3).to(self.device)
            self.model.load_state_dict(torch.load(model_path, map_location=self.device, weights_only=True))
            self.model.eval()
            logger.info(f"✅ Model loaded from {model_path}")
            
        except Exception as e:
            logger.error(f"❌ Failed to load model resources: {e}")
            self.model = None

    def _extract_features(self, snapshot):
        """
        Extract 40 features (10 levels * 4 stats) from snapshot dict.
        Matches DataHandler logic.
        """
        features = []
        bids = snapshot.get('bids', [])
        asks = snapshot.get('asks', [])
        
        # Ensure we have 10 levels
        for i in range(10):
            # Bid Price, Bid Vol
            if i < len(bids):
                features.extend([float(bids[i][0]), float(bids[i][1])])
            else:
                features.extend([0.0, 0.0])
                
            # Ask Price, Ask Vol
            if i < len(asks):
                features.extend([float(asks[i][0]), float(asks[i][1])])
            else:
                features.extend([0.0, 0.0])
                
        return np.array(features)

    def predict(self, session_id, snapshot):
        """
        Add snapshot to buffer and predict if buffer full.
        Returns: {up: float, neutral: float, down: float} or None
        """
        if self.model is None:
            return None
        
        # Rate limiting check
        import time
        current_time = time.time()
        last_time = self.last_inference_time.get(session_id, 0)
        
        if current_time - last_time < self.min_inference_interval:
            # Too soon, skip this prediction
            return None
            
        if session_id not in self.session_buffers:
            self.session_buffers[session_id] = deque(maxlen=100)
        
        # Extract features
        features = self._extract_features(snapshot)
        
        # Normalize
        features_norm = (features - self.mean) / self._std_safe

        self.session_buffers[session_id].append(features_norm)

        # Need exactly 100 samples
        if len(self.session_buffers[session_id]) < 100:
            return None
            
        # Prepare Tensor (1, 1, 100, 40)
        input_np = np.array(list(self.session_buffers[session_id]))
        input_tensor = torch.FloatTensor(input_np).unsqueeze(0).unsqueeze(0).to(self.device)
        
        # Saliency needs a backward pass (~2x the forward cost): at most once per saliency_interval per
        # session; in between, a forward pass only and the last top features (FIX_PLAN P7-13).
        last_saliency = self.last_saliency_time.get(session_id)
        want_saliency = last_saliency is None or current_time - last_saliency >= self.saliency_interval
        top_features = self.last_top_features.get(session_id, [])
        probs = None
        if not want_saliency:
            with torch.inference_mode():
                probs = torch.softmax(self.model(input_tensor), dim=1).cpu().numpy()[0]
        else:
            try:
                with torch.enable_grad(), _saliency_backend(self.device):
                    input_tensor_grad = input_tensor.clone().detach().requires_grad_(True)
                    output = self.model(input_tensor_grad)
                    probs_tensor = torch.softmax(output, dim=1)
                    probs = probs_tensor.detach().cpu().numpy()[0]
                
                    max_class_idx = int(torch.argmax(probs_tensor[0]))
                    self.model.zero_grad()
                    probs_tensor[0, max_class_idx].backward()
                
                    grads = input_tensor_grad.grad.data.abs().squeeze().cpu().numpy()
                    feature_importance = np.mean(grads, axis=0)
                
                    importance_sum = np.sum(feature_importance)
                    if importance_sum > 1e-8:
                        feature_importance = feature_importance / importance_sum
                
                    top_indices = np.argsort(feature_importance)[-5:][::-1]
                    top_features = [
                        {"name": FEATURE_NAMES[idx], "weight": float(feature_importance[idx])}
                        for idx in top_indices
                    ]
                    self.last_saliency_time[session_id] = current_time
                    self.last_top_features[session_id] = top_features
            except Exception as grad_err:
                logger.warning(f"Failed to calculate saliency: {grad_err}")
                # Fallback to no-grad forward pass
                with torch.no_grad():
                    output = self.model(input_tensor)
                    probs = torch.softmax(output, dim=1).cpu().numpy()[0]
        
        # Update last inference time
        self.last_inference_time[session_id] = current_time
            
        # Output is [Down, Neutral, Up]
        return {
            "down": float(probs[0]),
            "neutral": float(probs[1]),
            "up": float(probs[2]),
            "top_features": top_features
        }
    
    def predict_batch(self, session_snapshots: dict):
        """
        Batch inference for multiple sessions at once (GPU efficiency).
        Args:
            session_snapshots: {session_id: snapshot}
        Returns:
            {session_id: {up, neutral, down, top_features}} for ready sessions
        """
        if self.model is None:
            return {}
        
        import time
        current_time = time.time()
        
        # Filter sessions that are ready for inference
        ready_sessions = {}
        batch_inputs = []
        session_ids_order = []
        
        for session_id, snapshot in session_snapshots.items():
            # Rate limiting check
            last_time = self.last_inference_time.get(session_id, 0)
            if current_time - last_time < self.min_inference_interval:
                continue
            
            # Initialize buffer if needed
            if session_id not in self.session_buffers:
                self.session_buffers[session_id] = deque(maxlen=100)
            
            # Extract and normalize features
            features = self._extract_features(snapshot)
            features_norm = (features - self.mean) / self._std_safe
            
            self.session_buffers[session_id].append(features_norm)
            
            # Check if buffer is full
            if len(self.session_buffers[session_id]) == 100:
                input_np = np.array(list(self.session_buffers[session_id]))
                batch_inputs.append(input_np)
                session_ids_order.append(session_id)
        
        # No sessions ready for inference
        if not batch_inputs:
            return {}
        
        # Batch inference (N, 1, 100, 40)
        try:
            batch_tensor = torch.FloatTensor(np.array(batch_inputs)).unsqueeze(1).to(self.device)
            
            top_features_batch = {}
            try:
                with torch.enable_grad(), _saliency_backend(self.device):
                    batch_tensor_grad = batch_tensor.clone().detach().requires_grad_(True)
                    outputs = self.model(batch_tensor_grad)
                    probs_batch_tensor = torch.softmax(outputs, dim=1)
                    probs_batch = probs_batch_tensor.detach().cpu().numpy()
                    
                    for idx, session_id in enumerate(session_ids_order):
                        max_class_idx = int(np.argmax(probs_batch[idx]))
                        self.model.zero_grad()
                        is_last = (idx == len(session_ids_order) - 1)
                        probs_batch_tensor[idx, max_class_idx].backward(retain_graph=not is_last)
                        grads = batch_tensor_grad.grad.data[idx].abs().squeeze().cpu().numpy()
                        feature_importance = np.mean(grads, axis=0)
                        
                        importance_sum = np.sum(feature_importance)
                        if importance_sum > 1e-8:
                            feature_importance = feature_importance / importance_sum
                        
                        top_indices = np.argsort(feature_importance)[-5:][::-1]
                        top_features_batch[session_id] = [
                            {"name": FEATURE_NAMES[i], "weight": float(feature_importance[i])}
                            for i in top_indices
                        ]
            except Exception as grad_err:
                logger.warning(f"Failed to calculate batch saliency: {grad_err}")
                top_features_batch = {sid: [] for sid in session_ids_order}
                with torch.no_grad():
                    outputs = self.model(batch_tensor)
                    probs_batch = torch.softmax(outputs, dim=1).cpu().numpy()
            
            # Update results and timestamps
            for idx, session_id in enumerate(session_ids_order):
                probs = probs_batch[idx]
                ready_sessions[session_id] = {
                    "down": float(probs[0]),
                    "neutral": float(probs[1]),
                    "up": float(probs[2]),
                    "top_features": top_features_batch.get(session_id, [])
                }
                self.last_inference_time[session_id] = current_time
            
            logger.info(f"Batch inference completed for {len(ready_sessions)} sessions")
            
        except Exception as e:
            logger.error(f"Batch inference error: {e}")
            return {}
        
        return ready_sessions
    
    def cleanup_session(self, session_id: str):
        """Clean up session buffer when session ends."""
        if session_id in self.session_buffers:
            del self.session_buffers[session_id]
            logger.info(f"Cleaned up model buffer for session {session_id}")
        
        if session_id in self.last_inference_time:
            del self.last_inference_time[session_id]
        self.last_saliency_time.pop(session_id, None)
        self.last_top_features.pop(session_id, None)
    
    def get_stats(self) -> dict:
        """Get inference service statistics."""
        return {
            "active_sessions": len(self.session_buffers),
            "device": str(self.device),
            "model_loaded": self.model is not None,
            "buffer_sizes": {sid: len(buf) for sid, buf in self.session_buffers.items()}
        }
