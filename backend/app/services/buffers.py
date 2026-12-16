"""Thread-safe rolling buffer: each session's recent processed snapshots (written by the event loop, read by API threads)."""
import threading
from collections import deque


class SafeDataBuffer:
    """Thread-safe rolling buffer for snapshot data with automatic size control."""
    def __init__(self, max_size: int = 1000):
        self._buffer = deque(maxlen=max_size)
        self._lock = threading.Lock()
        self.max_size = max_size

    def append(self, item: dict):
        with self._lock:
            self._buffer.append(item)

    def get_all(self) -> list[dict]:
        with self._lock:
            return list(self._buffer)

    def get_latest(self):
        with self._lock:
            return self._buffer[-1] if self._buffer else None

    def get_last(self, n: int) -> list[dict]:
        with self._lock:
            buf_len = len(self._buffer)
            if buf_len == 0:
                return []
            return list(self._buffer)[-min(n, buf_len):]

    def clear(self):
        with self._lock:
            self._buffer.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)

    def __bool__(self) -> bool:
        with self._lock:
            return bool(self._buffer)
