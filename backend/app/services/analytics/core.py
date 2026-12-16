"""Python analytics engine: microstructure features (OFI, OBI, microprice, VPIN, volatility), regime clustering and anomaly detectors. Also the always-available fallback for the C++ engine."""
import math
import numpy as np
from datetime import datetime, timedelta
from sklearn.cluster import KMeans
from threadpoolctl import threadpool_limits
from collections import deque, defaultdict
from typing import Dict, List, Tuple, Optional
import threading
import time

class TradeClassifier:
    """
    Implements Lee-Ready algorithm for trade classification.
    Classifies trades as buyer-initiated or seller-initiated.
    """
    
    def __init__(self, tick_size: float = 0.01):
        self.tick_size = tick_size
        self.trade_history = deque(maxlen=1000)  # Track recent trades
        self.last_mid_price = None
        
    def classify_trade(self, trade_price: float, mid_price: float, 
                       best_bid: float, best_ask: float) -> str:
        """
        Classify trade using Lee-Ready algorithm (tick test).
        
        Returns:
            'buy' if buyer-initiated (aggressive buyer)
            'sell' if seller-initiated (aggressive seller)
            'unknown' if cannot determine
        """
        # Tick test: Compare trade price to mid-price
        if trade_price > mid_price:
            return 'buy'  # Above mid-price -> buyer-initiated
        elif trade_price < mid_price:
            return 'sell'  # Below mid-price -> seller-initiated
        else:
            # Trade at mid-price - use quote rule
            spread = best_ask - best_bid
            if spread < self.tick_size:
                return 'unknown'
                
            # Distance from best bid/ask
            dist_from_bid = trade_price - best_bid
            dist_from_ask = best_ask - trade_price
            
            if dist_from_bid < dist_from_ask:
                return 'sell'  # Closer to bid -> seller-initiated
            elif dist_from_ask < dist_from_bid:
                return 'buy'  # Closer to ask -> buyer-initiated
            else:
                return 'unknown'
    
    def calculate_effective_spread(self, trade_price: float, mid_price: float, 
                                   side: str) -> float:
        """
        Calculate effective spread.
        Effective Spread = 2 * |trade_price - mid_price|
        
        For buyer-initiated: 2 * (trade_price - mid_price)
        For seller-initiated: 2 * (mid_price - trade_price)
        """
        if side == 'buy':
            return 2 * (trade_price - mid_price)
        elif side == 'sell':
            return 2 * (mid_price - trade_price)
        else:
            return 2 * abs(trade_price - mid_price)
    
    def calculate_realized_spread(self, trade_price: float, mid_price_before: float,
                                  mid_price_after: float, side: str) -> float:
        """
        Calculate realized spread (price impact measure).
        Realized Spread = 2 * (trade_price - mid_price_after) for buy
                        = 2 * (mid_price_after - trade_price) for sell
        
        Measures the permanent price impact of the trade.
        """
        if side == 'buy':
            return 2 * (trade_price - mid_price_after)
        elif side == 'sell':
            return 2 * (mid_price_after - trade_price)
        else:
            return 0.0
    
    def update_trade_history(self, trade_info: dict):
        """Track trade for analysis."""
        self.trade_history.append({
            'timestamp': trade_info.get('timestamp', datetime.now()),
            'price': trade_info['price'],
            'volume': trade_info['volume'],
            'side': trade_info['side'],
            'effective_spread': trade_info.get('effective_spread', 0),
            'mid_price': trade_info['mid_price']
        })
    
    def detect_trade_anomalies(self) -> List[Dict]:
        """
        Detect unusual trade patterns using shared anomaly detection utilities.
        Returns list of anomaly dictionaries.
        """
        # AnomalyDetectionUtils is defined later in this module; resolved at call time.
        anomalies = []
        
        if len(self.trade_history) < 10:
            return anomalies
        
        recent_trades = list(self.trade_history)[-20:]
        volumes = [t['volume'] for t in recent_trades]
        
        # Use shared utility for volume anomaly detection
        volume_anomaly = AnomalyDetectionUtils.detect_volume_anomaly(
            volumes, recent_trades[-1]['volume'] if recent_trades else 0
        )
        if volume_anomaly:
            last_trade = recent_trades[-1]
            anomalies.append({
                'type': 'UNUSUAL_TRADE_SIZE',
                'severity': volume_anomaly['severity'],
                'message': f'Unusual trade size: {last_trade["volume"]} '
                          f'(z-score: {volume_anomaly["z_score"]:.2f})',
                'timestamp': last_trade['timestamp'],
                'trade_volume': last_trade['volume'],
                'avg_volume': volume_anomaly['avg'],
                'z_score': volume_anomaly['z_score']
            })
        
        # Use shared utility for rapid trading detection
        if len(recent_trades) >= 5:
            last_5_trades = recent_trades[-5:]
            rapid_trading = AnomalyDetectionUtils.detect_rapid_trading(
                last_5_trades, threshold_sec=0.1
            )
            if rapid_trading:
                anomalies.append({
                    'type': 'RAPID_TRADING',
                    'severity': 'medium',
                    'message': rapid_trading['message'],
                    'timestamp': last_5_trades[-1]['timestamp'],
                    'trade_count': rapid_trading['trade_count'],
                    'avg_interval_ms': rapid_trading['avg_interval_ms']
                })
        
        return anomalies

class AnomalyDetectionUtils:
    """Shared utilities for anomaly detection across different modules."""
    
    @staticmethod
    def detect_volume_anomaly(volumes: List[float], current_volume: float, 
                             threshold_sigma: float = 3.0) -> Optional[Dict]:
        """Detect volume anomalies using z-score method."""
        if len(volumes) < 2:
            return None
        
        # Optimization for small lists: avoid numpy overhead
        if len(volumes) < 20:
            avg_volume = sum(volumes) / len(volumes)
            variance = sum((x - avg_volume) ** 2 for x in volumes) / len(volumes)
            std_volume = variance ** 0.5
        else:
            avg_volume = np.mean(volumes)
            std_volume = np.std(volumes)
        
        if std_volume == 0:
            return None
        
        z_score = (current_volume - avg_volume) / std_volume
        
        if abs(z_score) > threshold_sigma:
            return {
                'z_score': z_score,
                'avg': avg_volume,
                'std': std_volume,
                'severity': 'medium' if abs(z_score) < 5 else 'high'
            }
        return None
    
    @staticmethod
    def detect_rapid_trading(trades: List[Dict], threshold_sec: float = 0.1) -> Optional[Dict]:
        """Detect rapid sequential trading patterns."""
        if len(trades) < 2:
            return None
        
        time_diffs = []
        for i in range(1, len(trades)):
            t1 = trades[i-1].get('timestamp')
            t2 = trades[i].get('timestamp')
            if isinstance(t1, datetime) and isinstance(t2, datetime):
                time_diffs.append((t2 - t1).total_seconds())
        
        if not time_diffs:
            return None
        
        # Optimization: use pure Python for mean of small lists
        if len(time_diffs) < 20:
            avg_interval = sum(time_diffs) / len(time_diffs)
        else:
            avg_interval = np.mean(time_diffs)

        if avg_interval < threshold_sec:
            return {
                'trade_count': len(trades),
                'total_time': sum(time_diffs),
                'avg_interval_ms': avg_interval * 1000,
                'message': f'Rapid sequential trades detected: '
                          f'{len(trades)} trades in {sum(time_diffs):.3f}s'
            }
        return None

class DataValidator:
    """Validates market data snapshots for sanity and completeness."""
    
    @staticmethod
    def validate_snapshot(snapshot: dict) -> Tuple[bool, List[str]]:
        """Validate a market snapshot. Returns (is_valid, list_of_errors)."""
        errors = []
        
        # Check required fields
        required_fields = ['bids', 'asks', 'mid_price']
        for field in required_fields:
            if field not in snapshot:
                errors.append(f"Missing required field: {field}")
        
        if errors:  # Can't continue validation without basic fields
            return False, errors
        
        bids = snapshot['bids']
        asks = snapshot['asks']
        mid_price = snapshot['mid_price']
        
        # Validate bids
        if not isinstance(bids, list) or len(bids) == 0:
            errors.append("Bids must be a non-empty list")
        else:
            for i, bid in enumerate(bids[:10]):  # Check first 10 levels
                if not isinstance(bid, list) or len(bid) != 2:
                    errors.append(f"Bid level {i} must be [price, volume]")
                    continue
                    
                price, volume = bid
                if not DataValidator._is_valid_number(price) or price <= 0:
                    errors.append(f"Bid level {i}: Invalid price {price}")
                if not DataValidator._is_valid_number(volume) or volume < 0:
                    errors.append(f"Bid level {i}: Invalid volume {volume}")
        
        # Validate asks
        if not isinstance(asks, list) or len(asks) == 0:
            errors.append("Asks must be a non-empty list")
        else:
            for i, ask in enumerate(asks[:10]):
                if not isinstance(ask, list) or len(ask) != 2:
                    errors.append(f"Ask level {i} must be [price, volume]")
                    continue
                    
                price, volume = ask
                if not DataValidator._is_valid_number(price) or price <= 0:
                    errors.append(f"Ask level {i}: Invalid price {price}")
                if not DataValidator._is_valid_number(volume) or volume < 0:
                    errors.append(f"Ask level {i}: Invalid volume {volume}")
        
        # Validate mid_price
        if not DataValidator._is_valid_number(mid_price) or mid_price <= 0:
            errors.append(f"Invalid mid_price: {mid_price}")
        
        # Cross-validation: bid < ask
        if len(bids) > 0 and len(asks) > 0 and not errors:
            best_bid = bids[0][0]
            best_ask = asks[0][0]
            
            if DataValidator._is_valid_number(best_bid) and DataValidator._is_valid_number(best_ask):
                if best_bid >= best_ask:
                    errors.append(f"Invalid book: best_bid ({best_bid}) >= best_ask ({best_ask})")
                
                spread = best_ask - best_bid
                if spread < 0:
                    errors.append(f"Negative spread: {spread}")
                elif spread > best_ask * 0.1:  # Spread > 10% of price is suspicious
                    errors.append(f"Suspiciously wide spread: {spread} ({spread/best_ask*100:.1f}%)")
        
        return len(errors) == 0, errors
    
    @staticmethod
    def _is_valid_number(value) -> bool:
        """Check if value is a valid number (not NaN, not Inf)."""
        try:
            if value is None:
                return False
            if isinstance(value, (int, float)):
                return math.isfinite(value)  # np.isnan/np.isinf on a Python scalar cost ~10x more (P2-12)
            return False
        except (TypeError, ValueError, OverflowError):
            return False
    
    @staticmethod
    def sanitize_snapshot(snapshot: dict) -> dict:
        """Attempt to fix common issues in snapshot data."""
        # Ensure numeric fields are clean
        if 'mid_price' in snapshot:
            snapshot['mid_price'] = DataValidator._sanitize_number(snapshot['mid_price'], default=100.0)
        
        # Clean bids and asks
        if 'bids' in snapshot:
            snapshot['bids'] = [
                [DataValidator._sanitize_number(p, 100.0), DataValidator._sanitize_number(v, 0.0)]
                for p, v in snapshot['bids']
            ]
        
        if 'asks' in snapshot:
            snapshot['asks'] = [
                [DataValidator._sanitize_number(p, 100.0), DataValidator._sanitize_number(v, 0.0)]
                for p, v in snapshot['asks']
            ]
        
        return snapshot
    
    @staticmethod
    def _sanitize_number(value, default=0.0):
        """Replace invalid numbers with default."""
        if DataValidator._is_valid_number(value):
            return float(value)
        return default
# Severity is always one of these lowercase strings (FIX_PLAN P2-7). Every producer emits lowercase,
# and AlertManager normalises anything else on the way in, so consumers (API, UI) can compare exactly.
SEVERITY_LEVELS = ("low", "medium", "high", "critical")


def normalize_severity(severity) -> str:
    """Return ``severity`` as one of SEVERITY_LEVELS (lowercase). Unknown values become 'medium'."""
    s = str(severity or "").strip().lower()
    return s if s in SEVERITY_LEVELS else "medium"


class AlertAuditLog:
    """Process-wide, thread-safe audit log of engine alerts from every session.

    Each session has its own AnalyticsEngine and AlertManager (dedup and escalation are
    per session); they all append here. Entries carry ``session_id``; ``/alerts/history`` and
    ``/alerts/stats`` pass the caller's session ids so users only see their own (FIX_PLAN P3-8).
    """
    def __init__(self, maxlen=1000):
        self._lock = threading.Lock()
        self._entries = deque(maxlen=maxlen)
        self._counts = defaultdict(int)
        self._total = 0

    def append(self, entry: dict):
        with self._lock:
            self._entries.append(entry)
            self._counts[entry.get("type", "UNKNOWN")] += 1
            self._total += 1

    def get_history(self, limit=100, session_id=None, session_ids=None):
        """Newest last. ``limit <= 0`` returns []. ``session_id`` / ``session_ids`` filter by session."""
        if limit <= 0:
            return []
        with self._lock:
            entries = list(self._entries)
        if session_id is not None:
            entries = [e for e in entries if e.get("session_id") == session_id]
        if session_ids is not None:
            entries = [e for e in entries if e.get("session_id") in session_ids]
        return entries[-limit:]

    def get_stats(self, session_ids=None):
        """Process-wide counts, or (with ``session_ids``) counts over the retained entries of those sessions."""
        with self._lock:
            if session_ids is None:
                return {
                    "total_alerts_logged": len(self._entries),
                    "total_alerts_since_start": self._total,
                    "alert_counts_by_type": dict(self._counts),
                    "sessions": len({e.get("session_id") for e in self._entries}),
                }
            entries = [e for e in self._entries if e.get("session_id") in session_ids]
        counts = defaultdict(int)
        for e in entries:
            counts[e.get("type", "UNKNOWN")] += 1
        return {
            "total_alerts_logged": len(entries),
            "total_alerts_since_start": len(entries),  # per-session lifetime totals aren't kept
            "alert_counts_by_type": dict(counts),
            "sessions": len({e.get("session_id") for e in entries}),
        }


class AlertManager:
    """Manages alert deduplication, severity escalation, and audit logging.

    Dedup key: (type, severity, side). It deliberately excludes the message and every numeric
    detail, which change on every tick and used to make the key unique (FIX_PLAN P2-7).
    """
    def __init__(self, dedup_window_seconds=5, audit_log: Optional["AlertAuditLog"] = None,
                 session_id: Optional[str] = None, escalation_window_seconds=60):
        self.audit_log = audit_log      # shared process-wide log (optional)
        self.session_id = session_id
        self.dedup_window = dedup_window_seconds
        self.recent_alerts = {}  # dedup key -> last_seen_timestamp
        self.alert_history = deque(maxlen=1000)  # Audit log
        self.alert_counts = defaultdict(int)  # lifetime count per alert type (stats only)
        # Escalation counts occurrences within a sliding window, not over the session's lifetime (FIX_PLAN P2-9)
        self.escalation_window = escalation_window_seconds
        self._recent_occurrences = defaultdict(deque)  # alert type -> times of non-suppressed alerts
        self.escalation_thresholds = {
            "SPOOFING": 3,  # Escalate after 3 occurrences within the window
            "DEPTH_SHOCK": 2,
            "HEAVY_IMBALANCE": 5
        }
        
    def _hash_alert(self, alert):
        """Dedup key: alert type + severity level (+ book side when the alert has one)."""
        side = alert.get('side')
        key = f"{alert['type']}|{normalize_severity(alert.get('severity'))}"
        if side:
            key += f"|{str(side).upper()}"
        return key
    
    def should_suppress(self, alert, current_time):
        """Check if alert should be suppressed due to recent occurrence."""
        alert['severity'] = normalize_severity(alert.get('severity'))
        alert_hash = self._hash_alert(alert)
        
        if alert_hash in self.recent_alerts:
            last_seen = self.recent_alerts[alert_hash]
            time_diff = (current_time - last_seen).total_seconds()
            
            if time_diff < self.dedup_window:
                return True  # Suppress duplicate
        
        # Update last seen time
        self.recent_alerts[alert_hash] = current_time
        return False
    
    def escalate_severity(self, alert, current_time: Optional[datetime] = None):
        """Escalate severity when an alert type recurs ``threshold`` times within ``escalation_window`` seconds."""
        alert_type = alert['type']
        alert['severity'] = normalize_severity(alert.get('severity'))
        self.alert_counts[alert_type] += 1
        now = current_time or datetime.now()
        recent = self._recent_occurrences[alert_type]
        recent.append(now)
        while recent and (now - recent[0]).total_seconds() > self.escalation_window:
            recent.popleft()

        if alert_type in self.escalation_thresholds:
            threshold = self.escalation_thresholds[alert_type]
            if len(recent) >= threshold:
                if alert['severity'] == 'high':
                    alert['severity'] = 'critical'
                    alert['message'] += (f" [ESCALATED: {len(recent)} occurrences in "
                                         f"{self.escalation_window:g}s]")
                elif alert['severity'] == 'medium':
                    alert['severity'] = 'high'
        
        return alert
    
    def log_alert(self, alert, timestamp):
        """Add alert to audit log (and to the shared process-wide log, if any)."""
        entry = {
            "timestamp": timestamp,
            "type": alert['type'],
            "severity": normalize_severity(alert.get('severity')),
            "message": alert['message']
        }
        self.alert_history.append(entry)
        if self.audit_log is not None:
            self.audit_log.append({**entry, "session_id": self.session_id})
    
    def get_alert_history(self, limit=100):
        """Retrieve recent alert history (newest last). ``limit <= 0`` returns an empty list."""
        if limit <= 0:
            return []
        return list(self.alert_history)[-limit:]
    
    def get_alert_stats(self):
        """Get statistics about alerts."""
        return {
            "total_alerts_logged": len(self.alert_history),
            "alert_counts_by_type": dict(self.alert_counts),
            "active_deduplications": len(self.recent_alerts)
        }
    
    def cleanup_old_deduplications(self, current_time):
        """Remove expired deduplication entries to prevent memory leak."""
        to_remove = []
        for alert_hash, last_seen in self.recent_alerts.items():
            if (current_time - last_seen).total_seconds() > self.dedup_window * 2:
                to_remove.append(alert_hash)
        
        for alert_hash in to_remove:
            del self.recent_alerts[alert_hash]

class MarketSimulator:
    def __init__(self):
        self.current_price = 100.0
        self.spread_mean = 0.05
        self.spread_std = 0.02
        self.time_step = timedelta(milliseconds=100)
        self.current_time = datetime.now()
        self.tick_size = 0.01
        self.depth_levels = 10
        self.cumulative_volume = 0
        self.last_trade_price = 100.0
        
        # Feature I: Endogenous Price Impact
        self.last_ofi = 0
        self.impact_coeff = 0.05 # Price impact per unit of normalized OFI
        
        # Feature J: Interactive Trading Desk
        self.pending_orders = []

    def update_ofi(self, ofi):
        """Updates the internal OFI state for price impact calculation."""
        self.last_ofi = ofi
        
    def place_order(self, side, quantity):
        """Receives an order from the user (via WebSocket)."""
        self.pending_orders.append({'side': side, 'quantity': quantity})

    def generate_snapshot(self):
        self.current_time += self.time_step
        
        # Feature I: Endogenous Price Impact
        # Price change is driven by Order Flow Imbalance + Noise
        impact = self.last_ofi * self.impact_coeff
        noise = np.random.normal(0, 0.05)
        shock = impact + noise
        
        # Feature J: Process User Orders
        user_trade_vol = 0
        user_trade_dir = 0
        
        if self.pending_orders:
            for order in self.pending_orders:
                qty = order['quantity']
                if order['side'] == 'buy':
                    shock += 0.5 # Buying pushes price up significantly
                    user_trade_vol += qty
                    user_trade_dir = 1
                elif order['side'] == 'sell':
                    shock -= 0.5 # Selling pushes price down
                    user_trade_vol += qty
                    user_trade_dir = -1
            self.pending_orders = [] # Clear processed orders
            
        self.current_price += shock
        
        # Simulate Spread Regime
        is_shock = np.random.random() < 0.05
        spread = max(self.tick_size, np.random.normal(self.spread_mean, self.spread_std))
        if is_shock:
            spread *= np.random.uniform(3, 5)
            
        mid_price = self.current_price
        best_bid = mid_price - (spread / 2)
        best_ask = mid_price + (spread / 2)
        
        # Generate Depth (L2 Data)
        bids = []
        asks = []
        pressure = np.clip(shock * 2, -0.5, 0.5)
        
        for i in range(self.depth_levels):
            bid_px = round(best_bid - (i * self.tick_size), 2)
            ask_px = round(best_ask + (i * self.tick_size), 2)
            vol_shape = 1000 * (1 + np.exp(-0.5 * (i - 2)**2)) 
            
            bid_vol = int(max(10, np.random.normal(vol_shape, vol_shape*0.2)) * (1 + pressure))
            ask_vol = int(max(10, np.random.normal(vol_shape, vol_shape*0.2)) * (1 - pressure))
            
            # HFT Noise Filter
            if np.random.random() < 0.1:
                bid_vol = int(bid_vol * 0.1)
                ask_vol = int(ask_vol * 0.1)

            bids.append([bid_px, bid_vol])
            asks.append([ask_px, ask_vol])
            
        # Simulate Trades (Feature G: Volume Generation)
        # Trade probability increases with volatility (shock)
        trade_vol = 0
        trade_direction = 0 # 0: None, 1: Buy, -1: Sell
        
        if user_trade_vol > 0:
            trade_vol = user_trade_vol
            trade_direction = user_trade_dir
            self.last_trade_price = best_ask if user_trade_dir == 1 else best_bid
            self.cumulative_volume += trade_vol
        elif np.random.random() < (0.3 + abs(shock)):
            trade_vol = int(np.random.exponential(100))
            # Direction depends on pressure
            if pressure > 0: # Buy Aggressor
                self.last_trade_price = best_ask
                trade_direction = 1
            else: # Sell Aggressor
                self.last_trade_price = best_bid
                trade_direction = -1
            self.cumulative_volume += trade_vol
        
        return {
            "timestamp": self.current_time.isoformat(),
            "mid_price": round(mid_price, 2),
            "bids": bids,
            "asks": asks,
            "spread": round(spread, 4),
            "trade_volume": trade_vol,
            "trade_direction": trade_direction,
            "cumulative_volume": self.cumulative_volume,
            "last_trade_price": round(self.last_trade_price, 2)
        }

# Core feature definitions shared with the C++ engine (cpp_engine/src/analytics_engine.cpp).
# Change them in both places; backend/tests/test_engine_parity.py checks they agree.
OFI_SCALE = 500.0          # ofi = clip(raw Cont OFI / OFI_SCALE, -1, 1)
OBI_LEVELS = 5             # obi = level-weighted (bid - ask) / total over the top OBI_LEVELS levels
class _RollingWindow:
    """The last ``size`` floats, readable as a contiguous, oldest-first numpy view (FIX_PLAN P2-12).

    Every value is written twice (at ``i`` and ``i + size``), so the current window is always one slice of the
    buffer. ``np.std`` over ``last(k)`` sees the same values in the same order as over ``list(deque)[-k:]``,
    so results are identical, without copying the deque on every snapshot.
    """

    def __init__(self, size: int):
        self.size = size
        self._buf = np.empty(2 * size, dtype=np.float64)
        self._pos = 0
        self._n = 0

    def append(self, value: float) -> None:
        self._buf[self._pos] = value
        self._buf[self._pos + self.size] = value
        self._pos = (self._pos + 1) % self.size
        self._n = min(self._n + 1, self.size)

    def __len__(self) -> int:
        return self._n

    def last(self, k: int) -> np.ndarray:
        """The newest ``min(k, len)`` values, oldest first (a view: don't keep it across appends)."""
        end = self._pos + self.size if self._n == self.size else self._pos
        return self._buf[end - min(k, self._n):end]


VOLATILITY_WINDOW = 20     # mid prices in the short realised-volatility window (regime feature)
GAP_VOLUME_THRESHOLD = 50  # a level with less volume than this is a liquidity gap

# Fields every engine's core must provide (Python: AnalyticsEngine._compute_core, C++: ProcessSnapshot).
CORE_FIELDS = (
    "mid_price", "spread", "best_bid", "best_ask", "q_bid", "q_ask",
    "ofi", "obi", "microprice", "divergence", "directional_prob",
    "gap_count", "gap_severity_score", "spoofing_risk", "volume_volatility",
    "volatility", "spread_z", "spread_std", "prev_avg_spread", "avg_l1_vol", "spoofing",
)


class AnalyticsEngine:
    """Stateful analytics for ONE stream of snapshots.

    Every backend session gets its own instance (FIX_PLAN P2-3); never share one between
    sessions, because OFI, EWMA baselines, VPIN buckets, detector history and the KMeans
    regime model all depend on the previous snapshots of the same stream.
    """
    def __init__(self, audit_log: Optional[AlertAuditLog] = None, session_id: Optional[str] = None):
        self.session_id = session_id
        self._lock = threading.RLock()
        self.history = deque(maxlen=600)
        self.window_size = 600 
        
        # Alert Management
        self.alert_manager = AlertManager(dedup_window_seconds=5, audit_log=audit_log, session_id=session_id)
        self.last_cleanup_time = datetime.now()
        
        # Feature F: Market State Clusters
        self.feature_history = deque(maxlen=600)
        self.kmeans = KMeans(n_clusters=4, random_state=42, n_init=10)
        self.is_fitted = False
        self.last_train_time = datetime.now()
        self.regime_labels = {0: "Calm", 1: "Stressed", 2: "Execution Hot", 3: "Manipulation Suspected"}
        
        # Background Training
        self.training_lock = threading.Lock()
        self.training_in_progress = False
        self.cluster_map = {}
        self.pending_training = False
        
        # Feature G: Microprice Divergence
        self.tick_size = 0.01
        
        # Feature F: OFI State
        self.prev_best_bid = None
        self.prev_best_ask = None
        self.prev_bid_q = 0
        self.prev_ask_q = 0
        
        # Feature H: V-PIN (Volume-Synchronized Probability of Informed Trading)
        self.bucket_size = 1000 # Volume per bucket
        self.current_bucket_vol = 0
        self.current_bucket_buy = 0
        self.current_bucket_sell = 0
        self.bucket_history = deque(maxlen=50) # Rolling window of Order Imbalances (OI)
        self.last_vpin = 0.0  # held between bucket completions (FIX_PLAN P2-11)
        
        # Liquidity Gap Tracking
        self.gap_history = deque(maxlen=100)
        self.gap_severity_history = deque(maxlen=100)
        
        # Spoofing Risk Tracking
        self.spoofing_risk_history = deque(maxlen=100)
        self.volume_volatility_history = deque(maxlen=20)
        self.spoofing_events_count = 0
        self._spoof_ticks = 0  # drives the event-count decay (every 10 snapshots)

        # Feature C, D, E State
        self.prev_bids = []
        self.prev_asks = []
        self.prev_total_bid_depth = 0
        self.prev_total_ask_depth = 0
        
        # Dynamic Baselines (EWMA)
        self.avg_spread = 0.05
        self.avg_spread_sq = 0.0025
        self.avg_l1_vol = 10.0
        self.alpha = 0.05 # Smoothing factor
        
        # Advanced Anomaly Detection - Fix #10
        # Quote Stuffing Detection
        self.order_event_timestamps = deque(maxlen=1000)
        self.quote_update_rate = deque(maxlen=50)
        self._ema_update_rate = 10.0  # Smoothed baseline for rate comparison
        
        # Layering Detection
        self.layering_history = deque(maxlen=50)  # Track layering patterns
        self.prev_depth_profile = {'bids': [], 'asks': []}
        
        # Momentum Ignition Detection
        self.aggressive_order_history = deque(maxlen=30)
        self.price_momentum = deque(maxlen=20)
        
        # Wash Trading Detection
        self.trade_pattern_buffer = deque(maxlen=100)  # Track trade patterns
        self.volume_clustering = deque(maxlen=50)
        
        # Iceberg Order Detection
        self.iceberg_candidates = defaultdict(lambda: {'fills': 0, 'volume': 0, 'first_seen': None})
        self.repeated_fills_history = deque(maxlen=100)
        
        # Priority #14: Trade Data Integration
        self.trade_classifier = TradeClassifier(tick_size=0.01)
        self.mid_price_history = deque(maxlen=100)  # Track mid-prices for realized spread
        self.trade_metrics_history = deque(maxlen=1000)  # Store trade metrics

        # Realised volatility windows and EWMA-GARCH(1,1) state
        self._returns_history = _RollingWindow(3000)
        self._last_mid_price = None
        self._garch_variance = 1e-5
    
    def detect_advanced_anomalies(self, snapshot: dict) -> list:
        with self._lock:
            return self._detect_advanced_anomalies(snapshot)

    def _detect_advanced_anomalies(self, snapshot: dict) -> list:
        """
        Standalone method to detect advanced manipulation patterns.
        Can be called after C++ engine processing to add Python-only detection.
        Returns list of anomaly dictionaries.
        """
        anomalies = []
        
        bids = snapshot.get('bids', [])
        asks = snapshot.get('asks', [])
        mid_price = snapshot.get('mid_price', 100.0)
        
        if not bids or not asks:
            return anomalies
        
        current_l1_vol = (bids[0][1] + asks[0][1]) / 2
        current_time = datetime.now()
        
        # 1. Quote Stuffing Detection
        self.order_event_timestamps.append(current_time)
        one_sec_ago = current_time - timedelta(seconds=1)
        # Timestamps are appended in time order: count back from the newest instead of scanning all 1,000 (P2-12)
        update_rate = 0
        for t in reversed(self.order_event_timestamps):
            if t <= one_sec_ago:
                break
            update_rate += 1
        self.quote_update_rate.append(update_rate)
        
        avg_update_rate = np.mean(list(self.quote_update_rate)) if len(self.quote_update_rate) > 0 else 0
        
        self._ema_update_rate = 0.99 * self._ema_update_rate + 0.01 * update_rate
        
        if update_rate > 25 and update_rate > self._ema_update_rate * 3:
            anomalies.append({
                "type": "QUOTE_STUFFING",
                "severity": "critical",
                "message": f"Quote Stuffing: {update_rate} updates/sec (avg: {avg_update_rate:.1f})",
                "update_rate": update_rate,
                "avg_rate": avg_update_rate
            })
        
        # 2. Layering Detection
        bid_volumes = [b[1] for b in bids[:5]]
        ask_volumes = [a[1] for a in asks[:5]]
        
        bid_large_count = sum(1 for v in bid_volumes if v > (2 * self.avg_l1_vol))
        ask_large_count = sum(1 for v in ask_volumes if v > (2 * self.avg_l1_vol))
        
        if bid_large_count >= 3 and bid_large_count > ask_large_count + 2:
            layering_score = min(bid_large_count * 20, 100)
            anomalies.append({
                "type": "LAYERING",
                "severity": "critical" if layering_score > 70 else "high",
                "message": f"Layering: {bid_large_count} large orders on BID side",
                "side": "BID",
                "score": layering_score,
                "large_order_count": bid_large_count
            })
        elif ask_large_count >= 3 and ask_large_count > bid_large_count + 2:
            layering_score = min(ask_large_count * 20, 100)
            anomalies.append({
                "type": "LAYERING",
                "severity": "critical" if layering_score > 70 else "high",
                "message": f"Layering: {ask_large_count} large orders on ASK side",
                "side": "ASK",
                "score": layering_score,
                "large_order_count": ask_large_count
            })
        
        # 3. Momentum Ignition Detection
        price_change = 0
        if len(self.price_momentum) > 0:
            prev_mid = self.price_momentum[-1]
            price_change = (mid_price - prev_mid) / prev_mid if prev_mid > 0 else 0
        
        self.price_momentum.append(mid_price)
        
        if abs(price_change) > 0.002 and current_l1_vol > (2.5 * self.avg_l1_vol):
            if len(self.price_momentum) >= 3:
                recent_changes = [
                    (self.price_momentum[i] - self.price_momentum[i-1]) / self.price_momentum[i-1]
                    for i in range(-3, 0)
                ]
                same_direction = all(c > 0 for c in recent_changes) or all(c < 0 for c in recent_changes)
                
                if same_direction:
                    anomalies.append({
                        "type": "MOMENTUM_IGNITION",
                        "severity": "critical",
                        "message": f"Momentum Ignition: Rapid {'+' if price_change > 0 else ''}{price_change*100:.2f}% move",
                        "price_change_pct": price_change * 100,
                        "volume": current_l1_vol,
                        "direction": "UP" if price_change > 0 else "DOWN"
                    })
        
        # 4. Wash Trading Detection
        for i in range(min(3, len(bids), len(asks))):
            bid_px, bid_vol = bids[i]
            ask_px, ask_vol = asks[i]
            
            if abs(bid_vol - ask_vol) / max(bid_vol, ask_vol) < 0.05 and bid_vol > self.avg_l1_vol:
                self.volume_clustering.append({
                    "bid_price": bid_px,
                    "ask_price": ask_px,
                    "volume": (bid_vol + ask_vol) / 2,
                    "level": i
                })
        
        if len(self.volume_clustering) >= 5:
            recent_vols = [v['volume'] for v in list(self.volume_clustering)[-5:]]
            vol_std = np.std(recent_vols)
            vol_mean = np.mean(recent_vols)
            
            if vol_std / vol_mean < 0.1 and vol_mean > self.avg_l1_vol * 1.5:
                anomalies.append({
                    "type": "WASH_TRADING",
                    "severity": "high",
                    "message": f"Wash Trading: Repeated similar volumes ({vol_mean:.0f} ± {vol_std:.0f})",
                    "avg_volume": vol_mean,
                    "volume_variance": vol_std,
                    "pattern_count": len(recent_vols)
                })
        
        # 5. Iceberg Order Detection
        for i in range(min(3, len(bids))):
            price_key = f"BID_{bids[i][0]:.2f}"
            volume = bids[i][1]
            
            if price_key in self.iceberg_candidates:
                candidate = self.iceberg_candidates[price_key]
                candidate['fills'] += 1
                candidate['volume'] += volume
                
                if candidate['fills'] >= 8:
                    avg_fill_size = candidate['volume'] / candidate['fills']
                    if 0.8 * avg_fill_size <= volume <= 1.2 * avg_fill_size:
                        anomalies.append({
                            "type": "ICEBERG_ORDER",
                            "severity": "medium",
                            "message": f"Iceberg Order: {candidate['fills']} fills at {bids[i][0]:.2f} (BID side)",
                            "price": bids[i][0],
                            "side": "BID",
                            "fill_count": candidate['fills'],
                            "total_volume": candidate['volume'],
                            "avg_fill_size": avg_fill_size
                        })
                        del self.iceberg_candidates[price_key]
            else:
                self.iceberg_candidates[price_key] = {
                    'fills': 1,
                    'volume': volume,
                    'first_seen': current_time
                }
        
        for i in range(min(3, len(asks))):
            price_key = f"ASK_{asks[i][0]:.2f}"
            volume = asks[i][1]
            
            if price_key in self.iceberg_candidates:
                candidate = self.iceberg_candidates[price_key]
                candidate['fills'] += 1
                candidate['volume'] += volume
                
                if candidate['fills'] >= 8:
                    avg_fill_size = candidate['volume'] / candidate['fills']
                    if 0.8 * avg_fill_size <= volume <= 1.2 * avg_fill_size:
                        anomalies.append({
                            "type": "ICEBERG_ORDER",
                            "severity": "medium",
                            "message": f"Iceberg Order: {candidate['fills']} fills at {asks[i][0]:.2f} (ASK side)",
                            "price": asks[i][0],
                            "side": "ASK",
                            "fill_count": candidate['fills'],
                            "total_volume": candidate['volume'],
                            "avg_fill_size": avg_fill_size
                        })
                        del self.iceberg_candidates[price_key]
            else:
                self.iceberg_candidates[price_key] = {
                    'fills': 1,
                    'volume': volume,
                    'first_seen': current_time
                }
        
        # Cleanup old iceberg candidates
        five_min_ago = current_time - timedelta(minutes=5)
        old_keys = [k for k, v in self.iceberg_candidates.items() if v['first_seen'] and v['first_seen'] < five_min_ago]
        for key in old_keys:
            del self.iceberg_candidates[key]
        
        return anomalies
    
    def _train_kmeans_background(self, feature_data):
        """Train K-Means in background thread to avoid blocking."""
        try:
            self.training_in_progress = True
            
            # Create a new model instance for training
            new_kmeans = KMeans(n_clusters=4, random_state=42, n_init=10)
            # One OpenMP thread (FIX_PLAN P2-12): on 600 x 4 points sklearn's default (every core) spends
            # its time on thread start-up; one thread is ~10x faster with the same centres (to 1 ulp).
            # omp_set_num_threads applies to the calling thread only, so other threads are unaffected.
            with threadpool_limits(limits=1, user_api="openmp"):
                new_kmeans.fit(feature_data)
            
            # Calculate cluster mapping
            centers = new_kmeans.cluster_centers_
            stress_scores = centers[:, 0] + centers[:, 2] + centers[:, 3]
            sorted_indices = np.argsort(stress_scores)
            new_cluster_map = {original_idx: new_rank for new_rank, original_idx in enumerate(sorted_indices)}
            
            # Atomically update the model
            with self.training_lock:
                self.kmeans = new_kmeans
                self._kmeans_centers = np.ascontiguousarray(new_kmeans.cluster_centers_, dtype=np.float64)
                self.cluster_map = new_cluster_map
                self.is_fitted = True
                self.last_train_time = datetime.now()
        
        except Exception as e:
            print(f"Background K-Means training failed: {e}")
        finally:
            self.training_in_progress = False
            self.pending_training = False

    # ------------------------------------------------------------------
    # Snapshot processing
    #
    #   process_snapshot()  = _prepare -> _compute_core -> _compute_extended   (Python engine)
    #   prepare_snapshot() + C++ core + enrich()                              (C++ engine)
    #
    # The C++ engine (cpp_engine/src/analytics_engine.cpp) implements _compute_core with the
    # same formulas and returns the same CORE_FIELDS. Everything else (KMeans regime, VPIN and
    # trade metrics, realised/GARCH volatility, liquidity-gap detail, every anomaly and the
    # AlertManager) always runs here, so the snapshot schema is identical whichever engine
    # computed the core (FIX_PLAN P2-5). See docs/architecture/components.md.
    # ------------------------------------------------------------------

    def process_snapshot(self, snapshot):
        """Full Python path: validate, compute core features, then the Python-only features."""
        ok, prepared = self._prepare(snapshot)
        if not ok:
            return prepared
        return self.process_prepared(prepared)

    def process_prepared(self, snapshot):
        """Python path for a snapshot already returned by :meth:`prepare_snapshot`."""
        with self._lock:
            snapshot = dict(snapshot)
            core = self._compute_core(snapshot)
            return self._compute_extended(snapshot, core)

    def prepare_snapshot(self, snapshot):
        """Validate and sanitise a *copy* of ``snapshot``.

        Returns ``(True, prepared_snapshot)`` or ``(False, error_result)``. The caller's dict is
        never modified: in LIVE mode one snapshot dict is shared by every session.
        """
        return self._prepare(snapshot)

    def enrich(self, snapshot, core):
        """Python-only features on top of ``core`` computed elsewhere (the C++ engine).

        ``snapshot`` must come from :meth:`prepare_snapshot`; ``core`` must hold CORE_FIELDS.
        """
        with self._lock:
            return self._compute_extended(dict(snapshot), core)

    @staticmethod
    def _prepare(snapshot):
        snapshot = dict(snapshot)
        is_valid, validation_errors = DataValidator.validate_snapshot(snapshot)
        if not is_valid:
            # Log validation errors
            print(f"WARNING: Data validation failed: {validation_errors}")
            # Attempt to sanitize
            snapshot = DataValidator.sanitize_snapshot(snapshot)
            # Re-validate
            is_valid, validation_errors = DataValidator.validate_snapshot(snapshot)
            if not is_valid:
                # Still invalid, return minimal safe snapshot
                return False, {
                    **snapshot,
                    'anomalies': [{
                        'type': 'DATA_VALIDATION_ERROR',
                        'severity': 'critical',
                        'message': f"Invalid data: {', '.join(validation_errors[:3])}"
                    }]
                }
        return True, snapshot

    def _compute_core(self, snapshot):
        """Core features shared with the C++ engine. Keep in step with analytics_engine.cpp."""
        bids = snapshot['bids']
        asks = snapshot['asks']
        mid_price = snapshot['mid_price']

        # L1 Metrics
        best_bid_px, best_bid_q = bids[0]
        best_ask_px, best_ask_q = asks[0]

        # --- Order Flow Imbalance (Cont et al.), L1, against this session's previous snapshot ---
        ofi = 0.0
        if self.prev_best_bid is not None:
            # Bid OFI
            if best_bid_px > self.prev_best_bid:
                ofi += best_bid_q
            elif best_bid_px < self.prev_best_bid:
                ofi -= self.prev_bid_q
            else: # Price unchanged
                ofi += (best_bid_q - self.prev_bid_q)

            # Ask OFI (Inverted logic for supply)
            if best_ask_px > self.prev_best_ask:
                ofi += self.prev_ask_q
            elif best_ask_px < self.prev_best_ask:
                ofi -= best_ask_q
            else:
                ofi -= (best_ask_q - self.prev_ask_q)

        # Update state for next tick
        self.prev_best_bid = best_bid_px
        self.prev_best_ask = best_ask_px
        self.prev_bid_q = best_bid_q
        self.prev_ask_q = best_ask_q

        # Normalize OFI to [-1, 1]
        ofi_normalized = float(np.clip(ofi / OFI_SCALE, -1, 1))

        spread = best_ask_px - best_bid_px

        # --- Multi-level weighted OBI over the top OBI_LEVELS levels (weights exp(-0.5*i)) ---
        w_obi_bid = 0.0
        w_obi_ask = 0.0
        total_w = 0.0
        for i in range(min(OBI_LEVELS, len(bids), len(asks))):
            weight = np.exp(-0.5 * i) # Decay weight: 1.0, 0.6, 0.36...
            w_obi_bid += bids[i][1] * weight
            w_obi_ask += asks[i][1] * weight
            total_w += (bids[i][1] + asks[i][1]) * weight
        obi = (w_obi_bid - w_obi_ask) / total_w if total_w > 1e-9 else 0.0

        # Microprice
        total_q_1 = best_bid_q + best_ask_q
        if total_q_1 > 1e-9:  # Safe threshold
            microprice = (best_bid_q * best_ask_px + best_ask_q * best_bid_px) / total_q_1
        else:
            microprice = (best_ask_px + best_bid_px) / 2

        # Divergence -> directional probability (percent)
        divergence = microprice - mid_price
        divergence_score = divergence / self.tick_size
        exponent = min(max(-2.0 * divergence_score, -500.0), 500.0)
        directional_prob = 100.0 / (1.0 + np.exp(exponent))

        # --- Short-window realised volatility (regime feature) ---
        self.history.append(mid_price)
        volatility = 0.0
        if len(self.history) >= VOLATILITY_WINDOW:
            hist = self.history  # deque: index from the right instead of copying all 600 entries
            prices = np.array([hist[i] for i in range(-VOLATILITY_WINDOW, 0)])
            log_returns = np.diff(np.log(prices))
            volatility = float(np.std(log_returns) * 1000)

        # --- Dynamic spread z-score (EWMA) ---
        prev_avg_spread = self.avg_spread
        self.avg_spread = (1 - self.alpha) * self.avg_spread + self.alpha * spread
        self.avg_spread_sq = (1 - self.alpha) * self.avg_spread_sq + self.alpha * (spread ** 2)
        std_spread = float(np.sqrt(max(0, self.avg_spread_sq - self.avg_spread**2)))
        spread_z = (spread - self.avg_spread) / max(std_spread, 1e-6)

        # --- Liquidity gap counts (detail is built in _compute_extended) ---
        gap_count = 0
        gap_severity_score = 0
        for side in (bids, asks):
            for i in range(min(10, len(side))):
                if side[i][1] < GAP_VOLUME_THRESHOLD:
                    gap_count += 1
                    gap_severity_score += (10 - i) * 2  # gaps near the top of book weigh more

        # --- L1 volume baseline and volume volatility ---
        current_l1_vol = (best_bid_q + best_ask_q) / 2
        self.avg_l1_vol = (1 - self.alpha) * self.avg_l1_vol + self.alpha * current_l1_vol
        self.volume_volatility_history.append(current_l1_vol)
        volume_volatility = 0.0
        if len(self.volume_volatility_history) > 5:
            vol_array = np.array(list(self.volume_volatility_history))
            volume_volatility = float(np.std(vol_array) / (np.mean(vol_array) + 1e-6))

        # --- Spoofing-like behaviour: a large L1 order (> 3x avg) vanishes (< 0.3x avg) at the same price ---
        spoofing = None
        if self.prev_bids:
            prev_px, prev_q = self.prev_bids[0]
            if prev_q > (3 * self.avg_l1_vol) and best_bid_q < (0.3 * self.avg_l1_vol) and abs(best_bid_px - prev_px) < 0.001:
                spoofing = {"side": "BID", "volume_ratio": prev_q / max(best_bid_q, 1), "price_level": best_bid_px}
                self.spoofing_events_count += 1
        if self.prev_asks:
            prev_px, prev_q = self.prev_asks[0]
            if prev_q > (3 * self.avg_l1_vol) and best_ask_q < (0.3 * self.avg_l1_vol) and abs(best_ask_px - prev_px) < 0.001:
                spoofing = {"side": "ASK", "volume_ratio": prev_q / max(best_ask_q, 1), "price_level": best_ask_px}
                self.spoofing_events_count += 1
        self.prev_bids = bids
        self.prev_asks = asks

        # --- Spoofing risk, 0-1 (FIX_PLAN P2-1): volume volatility + recent events + L1 size ---
        base_risk = min(volume_volatility * 0.5, 0.3)
        event_risk = min(self.spoofing_events_count * 0.05, 0.4)
        size_risk = 0.0
        if current_l1_vol > (4 * self.avg_l1_vol):
            size_risk = 0.3
        elif current_l1_vol > (2 * self.avg_l1_vol):
            size_risk = 0.15
        spoofing_risk = min(base_risk + event_risk + size_risk, 1.0)

        # Decay the event count by one every 10 snapshots
        self._spoof_ticks += 1
        if self._spoof_ticks % 10 == 0:
            self.spoofing_events_count = max(0, self.spoofing_events_count - 1)
        self.spoofing_risk_history.append(spoofing_risk)

        return {
            "mid_price": mid_price,
            "spread": spread,
            "best_bid": best_bid_px,
            "best_ask": best_ask_px,
            "q_bid": best_bid_q,
            "q_ask": best_ask_q,
            "ofi": ofi_normalized,
            "obi": obi,
            "microprice": microprice,
            "divergence": divergence,
            "directional_prob": directional_prob,
            "gap_count": gap_count,
            "gap_severity_score": gap_severity_score,
            "spoofing_risk": spoofing_risk,
            "volume_volatility": volume_volatility,
            "volatility": volatility,
            "spread_z": spread_z,
            "spread_std": std_spread,
            "prev_avg_spread": prev_avg_spread,
            "avg_l1_vol": self.avg_l1_vol,
            "spoofing": spoofing,
        }

    def _compute_extended(self, snapshot, core):
        """Python-only features and every anomaly, from the prepared snapshot plus ``core``."""
        processing_start = time.time()

        bids = snapshot['bids']
        asks = snapshot['asks']
        mid_price = snapshot['mid_price']
        spread = core['spread']
        best_bid_px = core['best_bid']
        best_ask_px = core['best_ask']
        obi = core['obi']
        ofi_normalized = core['ofi']
        volatility = core['volatility']
        spoofing_risk = core['spoofing_risk']

        # Keep the detectors' L1 baseline in step with whichever engine computed the core.
        self.avg_l1_vol = core['avg_l1_vol']

        # --- Feature H: V-PIN Calculation (Priority #14) ---
        # Track mid-price history for realized spread calculations
        self.mid_price_history.append(mid_price)

        # Process trade data if present
        trade_volume = snapshot.get('trade_volume', 0)
        trade_price = snapshot.get('last_trade_price', mid_price)

        trade_side = None
        effective_spread = 0
        realized_spread = 0

        if trade_volume > 0:
            # Classify trade using Lee-Ready algorithm
            trade_side = self.trade_classifier.classify_trade(
                trade_price, mid_price, best_bid_px, best_ask_px
            )

            # Calculate effective spread
            effective_spread = self.trade_classifier.calculate_effective_spread(
                trade_price, mid_price, trade_side
            )

            # Calculate realized spread (if we have previous mid-price)
            if len(self.mid_price_history) >= 2:
                mid_price_before = self.mid_price_history[-2]
                realized_spread = self.trade_classifier.calculate_realized_spread(
                    trade_price, mid_price_before, mid_price, trade_side
                )

            # Update V-PIN buckets
            if trade_side == 'buy':
                self.current_bucket_buy += trade_volume
            elif trade_side == 'sell':
                self.current_bucket_sell += trade_volume

            self.current_bucket_vol += trade_volume

            # Record trade info
            trade_info = {
                'timestamp': snapshot.get('timestamp', datetime.now().isoformat()),
                'price': trade_price,
                'volume': trade_volume,
                'side': trade_side,
                'effective_spread': effective_spread,
                'realized_spread': realized_spread,
                'mid_price': mid_price
            }
            self.trade_classifier.update_trade_history(trade_info)
            self.trade_metrics_history.append(trade_info)

            # Complete bucket and calculate V-PIN
            if self.current_bucket_vol >= self.bucket_size:
                # Calculate order imbalance for this bucket
                total_vol = self.current_bucket_buy + self.current_bucket_sell
                if total_vol > 0:
                    bucket_oi = abs(self.current_bucket_buy - self.current_bucket_sell) / total_vol
                    self.bucket_history.append(bucket_oi)

                # Calculate V-PIN as average of recent bucket imbalances
                if len(self.bucket_history) >= 10:  # Need sufficient history
                    self.last_vpin = float(np.mean(self.bucket_history))

                # Reset bucket
                self.current_bucket_vol = 0
                self.current_bucket_buy = 0
                self.current_bucket_sell = 0

        snapshot['spread'] = round(spread, 4)
        snapshot['obi'] = round(obi, 4)
        snapshot['ofi'] = round(ofi_normalized, 4)
        # VPIN needs trade prints. The L2 replay and the Binance depth stream carry none, so it stays 0 there and
        # vpin_available is False; the UI shows "n/a" instead of a misleading 0 (FIX_PLAN P2-11). It used to be
        # non-zero only on the snapshot that completed a bucket; the last value is now held until the next one.
        vpin_available = len(self.bucket_history) >= 10
        vpin = self.last_vpin if vpin_available else 0.0
        snapshot['vpin'] = round(vpin, 4) # Feature H (Priority #14)
        snapshot['vpin_available'] = vpin_available
        snapshot['microprice'] = round(core['microprice'], 2)
        snapshot['divergence'] = round(core['divergence'], 4)
        snapshot['directional_prob'] = round(core['directional_prob'], 1)

        # Priority #14: Add trade metrics
        if trade_volume > 0:
            snapshot['trade_side'] = trade_side
            snapshot['effective_spread'] = round(effective_spread, 4)
            snapshot['realized_spread'] = round(realized_spread, 4)
            snapshot['trade_classified'] = True
        else:
            snapshot['trade_classified'] = False

        # Add L1 fields
        snapshot['best_bid'] = best_bid_px
        snapshot['best_ask'] = best_ask_px
        snapshot['q_bid'] = core['q_bid']
        snapshot['q_ask'] = core['q_ask']

        # --- Market regime: KMeans over [spread_z, |obi|, volatility, |ofi|] ---
        feature_vector = [core['spread_z'], abs(obi), volatility, abs(ofi_normalized)]
        self.feature_history.append(feature_vector)

        # Clustering
        regime = 0
        if len(self.feature_history) > 50:
            # Check if we need to retrain (every 10 seconds)
            should_retrain = (not self.is_fitted or
                            (datetime.now() - self.last_train_time).total_seconds() > 10)

            # Trigger background training if needed and not already running
            if should_retrain and not self.training_in_progress and not self.pending_training:
                self.pending_training = True
                X = np.array(list(self.feature_history))  # Copy data
                training_thread = threading.Thread(
                    target=self._train_kmeans_background,
                    args=(X,),
                    daemon=True
                )
                training_thread.start()

            # Use existing model for prediction (non-blocking)
            if self.is_fitted:
                with self.training_lock:
                    try:
                        # Nearest centre, as KMeans.predict computes it, without sklearn's per-call
                        # input validation (~0.1 ms per snapshot; FIX_PLAN P2-12)
                        d = self._kmeans_centers - np.asarray(feature_vector, dtype=np.float64)
                        raw_cluster = int(np.argmin(np.einsum("ij,ij->i", d, d)))
                        regime = self.cluster_map.get(raw_cluster, 0)
                    except Exception:
                        # If prediction fails, default to regime 0
                        regime = 0

        # regime and regime_label always describe the same KMeans cluster (FIX_PLAN P2-2).
        # The rule-based label is a separate field, regime_rule, set below.
        snapshot['regime'] = int(regime)
        snapshot['regime_label'] = self.regime_labels.get(regime, "Unknown")

        # Anomalies
        anomalies = []

        # --- Feature C: Liquidity Gaps (detail; counts come from the core) ---
        gaps = []
        gap_levels = []
        total_gap_volume = 0
        liquidity_gaps = []  # For detailed gap analysis

        for i in range(min(10, max(len(bids), len(asks)))):
            for side_name, levels in (("bid", bids), ("ask", asks)):
                if i >= len(levels) or levels[i][1] >= GAP_VOLUME_THRESHOLD:
                    continue
                price, volume = levels[i]
                gaps.append(f"{side_name.capitalize()} L{i+1}")
                gap_levels.append(i+1)
                total_gap_volume += volume
                # Add detailed gap info for visualization
                liquidity_gaps.append({
                    "price": price,
                    "volume": volume,
                    "side": side_name,
                    "level": i + 1,
                    "risk_score": min(100, (10 - i) * 15 + (GAP_VOLUME_THRESHOLD - volume) * 2)
                })

        # Track gap metrics for graphing
        self.gap_history.append(core['gap_count'])
        self.gap_severity_history.append(core['gap_severity_score'])

        if gaps:
            severity = "critical" if len(gaps) > 6 or any(level <= 2 for level in gap_levels) else "high" if len(gaps) > 3 else "medium"
            anomalies.append({
                "type": "LIQUIDITY_GAP",
                "severity": severity,
                "message": f"Liquidity Gaps at {len(gaps)} levels: {', '.join(gaps[:5])}{'...' if len(gaps) > 5 else ''}",
                "gap_count": len(gaps),
                "affected_levels": gap_levels,
                "total_gap_volume": total_gap_volume,
                "gap_severity_score": core['gap_severity_score']
            })

        # --- Feature E: Depth Shocks ---
        total_bid_depth = sum(b[1] for b in bids)
        total_ask_depth = sum(a[1] for a in asks)

        if self.prev_total_bid_depth > 1e-9 and self.prev_total_ask_depth > 1e-9:  # Safe threshold
            bid_drop = (self.prev_total_bid_depth - total_bid_depth) / self.prev_total_bid_depth
            ask_drop = (self.prev_total_ask_depth - total_ask_depth) / self.prev_total_ask_depth

            if bid_drop > 0.3 or ask_drop > 0.3:
                anomalies.append({
                    "type": "DEPTH_SHOCK",
                    "severity": "high",
                    "message": f"Depth Shock! (Bid: -{bid_drop:.0%}, Ask: -{ask_drop:.0%})"
                })

        # --- Spread shock: spread above 3x its EWMA baseline (same rule as the C++ engine) ---
        prev_avg_spread = core['prev_avg_spread']
        if spread > 0 and prev_avg_spread > 0 and spread > 3 * prev_avg_spread:
            anomalies.append({
                "type": "SPREAD_SHOCK",
                "severity": "medium",
                "message": f"Wide spread detected: {spread:.4f} (avg {prev_avg_spread:.4f})",
                "spread_value": spread,
                "avg_spread": prev_avg_spread
            })

        # --- Feature D: Spoofing-like Behavior (detected in the core) ---
        spoof = core.get('spoofing')
        if spoof:
            anomalies.append({
                "type": "SPOOFING",
                "severity": "critical",
                "message": f"Potential Spoofing: Large {spoof['side']} order cancelled (Volume dropped {spoof['volume_ratio']:.1f}x)",
                "side": spoof['side'],
                "volume_ratio": spoof['volume_ratio'],
                "price_level": spoof['price_level'],
                "spoofing_risk": round(spoofing_risk, 4)
            })

        # --- Advanced Anomaly Detection (Fix #10) ---
        anomalies.extend(self._detect_advanced_anomalies(snapshot))

        # Update State
        self.prev_total_bid_depth = total_bid_depth
        self.prev_total_ask_depth = total_ask_depth
        self.prev_depth_profile = {'bids': bids[:10], 'asks': asks[:10]}

        if abs(obi) > 0.5:
            anomalies.append({
                "type": "HEAVY_IMBALANCE",
                "severity": "high",
                "message": f"Heavy {'BUY' if obi > 0 else 'SELL'} Pressure (OBI: {obi:.2f})",
                "side": "BID" if obi > 0 else "ASK"
            })
        if regime == 1:
             anomalies.append({
                "type": "REGIME_STRESS",
                "severity": "medium",
                "message": f"Market Regime: Stressed (Vol: {volatility:.4f})"
            })
        if regime == 3:
             anomalies.append({
                "type": "REGIME_CRISIS",
                "severity": "critical",
                "message": "Market Regime: CRITICAL/MANIPULATION"
            })

        # Priority #14: Trade Anomaly Detection
        trade_anomalies = self.trade_classifier.detect_trade_anomalies()
        anomalies.extend(trade_anomalies)

        # Process alerts through AlertManager
        current_time = datetime.now()
        filtered_anomalies = []

        for alert in anomalies:
            # Check deduplication
            if not self.alert_manager.should_suppress(alert, current_time):
                # Escalate if needed
                alert = self.alert_manager.escalate_severity(alert, current_time)
                # Log to audit trail
                self.alert_manager.log_alert(alert, snapshot.get('timestamp', current_time.isoformat()))
                filtered_anomalies.append(alert)

        # Periodic cleanup of old deduplication entries
        if (current_time - self.last_cleanup_time).total_seconds() > 60:
            self.alert_manager.cleanup_old_deduplications(current_time)
            self.last_cleanup_time = current_time

        snapshot['anomalies'] = filtered_anomalies

        # Processing time budget check
        processing_time_ms = (time.time() - processing_start) * 1000
        if processing_time_ms > 100:  # Warn if processing takes > 100ms
            snapshot['anomalies'].append({
                'type': 'PROCESSING_SLOW',
                'severity': 'medium',
                'message': f'Slow processing: {processing_time_ms:.1f}ms'
            })

        # Add graphing metrics
        snapshot['gap_count'] = int(core['gap_count'])
        snapshot['gap_severity_score'] = core['gap_severity_score']
        snapshot['spoofing_risk'] = round(spoofing_risk, 4)  # 0-1 (FIX_PLAN P2-1)
        snapshot['volume_volatility'] = core['volume_volatility']
        # Realized Volatility & EWMA GARCH(1,1)
        if self._last_mid_price is not None and self._last_mid_price > 0:
            ret = np.log(mid_price / self._last_mid_price)
            self._returns_history.append(ret)
            # EWMA GARCH update
            omega = 1e-6
            alpha = 0.05
            beta = 0.90
            self._garch_variance = omega + alpha * (ret ** 2) + beta * self._garch_variance
        self._last_mid_price = mid_price

        vol_10 = 0.0
        vol_60 = 0.0
        vol_300 = 0.0
        if len(self._returns_history) >= 10:
            vol_10 = float(np.std(self._returns_history.last(100)) * 1000)
        if len(self._returns_history) >= 60:
            vol_60 = float(np.std(self._returns_history.last(600)) * 1000)
        if len(self._returns_history) >= 300:
            vol_300 = float(np.std(self._returns_history.last(3000)) * 1000)

        garch_forecast = float(np.sqrt(self._garch_variance) * 1000)

        # --- Rule-based market state (separate from the KMeans regime, FIX_PLAN P2-2) ---
        z_score_spread = abs(core['spread_z']) if core['spread_std'] > 1e-5 else 0.0
        vpin_val = snapshot.get('vpin', 0.0)

        if spoofing_risk > 0.6:
            regime_rule = "Manipulated"
        elif z_score_spread > 2.0 or vol_10 > 2.5:
            regime_rule = "Stressed"
        elif vpin_val > 0.5 or abs(ofi_normalized) > 0.4:  # 0.4 = raw OFI 200 at OFI_SCALE 500
            regime_rule = "Trending"
        else:
            regime_rule = "Calm"

        snapshot['volatility_10s'] = vol_10
        snapshot['volatility_60s'] = vol_60
        snapshot['volatility_300s'] = vol_300
        snapshot['garch_volatility'] = garch_forecast
        snapshot['regime_rule'] = regime_rule

        snapshot['liquidity_gaps'] = liquidity_gaps  # Add detailed gap data for visualization

        return snapshot

def db_row_to_snapshot(row):
    bids = []
    asks = []

    for i in range(1, 11):
        bids.append([
            float(row[f"bid_price_{i}"]),
            float(row[f"bid_volume_{i}"])
        ])
        asks.append([
            float(row[f"ask_price_{i}"]),
            float(row[f"ask_volume_{i}"])
        ])

    # Compute mid-price from L1
    best_bid = bids[0][0]
    best_ask = asks[0][0]
    mid_price = (best_bid + best_ask) / 2

    snapshot = {
        "timestamp": row["ts"],
        "bids": bids,
        "asks": asks,
        "mid_price": round(mid_price, 2)
    }

    return snapshot
