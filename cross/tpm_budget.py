from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class CapturePolicy:
    jpeg_width: int
    jpeg_quality: int
    min_interval_s: float
    diff_threshold: float
    allow_auto_frames: bool
    throttled: bool


class TpmBudgeter:
    """
    Rolling 60-second input token tracker built for Gemini Live free tier (65,000 TPM).
    Automatically downshifts screen capture resolution/rate before hitting 429 limits.
    """

    def __init__(self, cap_tpm: int = 65_000, window_s: float = 60.0) -> None:
        self.cap_tpm = max(10_000, cap_tpm)
        self.window_s = window_s
        self._events: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_s
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def record(self, tokens: int, now: float | None = None) -> None:
        if tokens <= 0:
            return
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._prune(ts)
            self._events.append((ts, tokens))

    def record_audio_pcm(self, num_bytes: int, sample_rate: int = 16_000) -> int:
        # 16-bit mono PCM = 2 bytes/sample; Gemini Live audio ~32 input tokens/sec
        duration_s = num_bytes / max(1, sample_rate * 2)
        est = max(1, int(round(duration_s * 32.0)))
        self.record(est)
        return est

    def record_image(self, width: int, height: int) -> int:
        # Conservative tile-based estimate (258 tok per ~768px tile)
        tiles = max(1, ((width + 767) // 768) * ((height + 767) // 768))
        est = min(1_600, tiles * 258)
        self.record(est)
        return est

    def record_text(self, text: str) -> int:
        est = max(1, len(text) // 4)
        self.record(est)
        return est

    def current_tpm(self, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._prune(ts)
            return sum(tok for _, tok in self._events)

    def utilization(self, now: float | None = None) -> float:
        return min(1.0, self.current_tpm(now) / self.cap_tpm)

    def capture_policy(self, base_width: int = 1280, base_quality: int = 75, now: float | None = None) -> CapturePolicy:
        used = self.current_tpm(now)
        ratio = used / self.cap_tpm
        if ratio >= 0.85:
            return CapturePolicy(
                jpeg_width=min(base_width, 640),
                jpeg_quality=50,
                min_interval_s=4.0,
                diff_threshold=0.06,
                allow_auto_frames=False,  # On-demand / post-action only
                throttled=True,
            )
        if ratio >= 0.65:
            return CapturePolicy(
                jpeg_width=min(base_width, 768),
                jpeg_quality=55,
                min_interval_s=2.0,
                diff_threshold=0.035,
                allow_auto_frames=True,
                throttled=True,
            )
        return CapturePolicy(
            jpeg_width=base_width,
            jpeg_quality=base_quality,
            min_interval_s=0.85,
            diff_threshold=0.012,
            allow_auto_frames=True,
            throttled=False,
        )
