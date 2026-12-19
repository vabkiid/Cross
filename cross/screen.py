from __future__ import annotations

import ctypes
import io
import time
from dataclasses import dataclass

import mss
import numpy as np
from PIL import Image


def enable_per_monitor_dpi_v2() -> None:
    """Must run before capturing coordinates or firing SendInput on scaled displays (125%/150%)."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


@dataclass(frozen=True)
class CapturedFrame:
    jpeg_bytes: bytes
    sent_width: int
    sent_height: int
    screen_left: int
    screen_top: int
    screen_width: int
    screen_height: int
    diff_score: float
    timestamp: float


class ScreenCapturer:
    """Change-gated, downscaled screen capture built to protect the 65k TPM Gemini Live budget."""

    def __init__(self, monitor_index: int = 1) -> None:
        self.monitor_index = monitor_index
        self._sct: mss.mss | None = None
        self._prev_thumb: np.ndarray | None = None
        self._last_sent_ts: float = 0.0
        self.last_monitor: dict[str, int] = {"left": 0, "top": 0, "width": 1920, "height": 1080}

    def _ensure_sct(self) -> mss.mss:
        if self._sct is None:
            self._sct = mss.mss()
        return self._sct

    def _grab_pil(self) -> tuple[Image.Image, dict[str, int]]:
        sct = self._ensure_sct()
        idx = self.monitor_index if self.monitor_index < len(sct.monitors) else 1
        mon = dict(sct.monitors[idx])
        self.last_monitor = mon
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return img, mon

    @staticmethod
    def compute_thumbnail(img: Image.Image) -> np.ndarray:
        thumb = img.resize((64, 36), Image.Resampling.BILINEAR).convert("L")
        return np.asarray(thumb, dtype=np.float32) / 255.0

    @staticmethod
    def mean_diff(prev: np.ndarray | None, curr: np.ndarray) -> float:
        if prev is None or prev.shape != curr.shape:
            return 1.0
        return float(np.mean(np.abs(curr - prev)))

    def grab_full_pil(self) -> tuple[Image.Image, dict[str, int]]:
        """Grabs full native resolution frame (used locally for WinRT OCR & box_2d grounding)."""
        return self._grab_pil()

    def capture_if_changed(
        self,
        max_width: int = 1280,
        quality: int = 75,
        diff_threshold: float = 0.015,
        min_interval_s: float = 0.9,
        force: bool = False,
        annotator=None,
    ) -> CapturedFrame | None:
        now = time.monotonic()
        if not force and (now - self._last_sent_ts) < min_interval_s:
            return None

        img, mon = self._grab_pil()
        thumb = self.compute_thumbnail(img)
        score = self.mean_diff(self._prev_thumb, thumb)
        if not force and score < diff_threshold:
            return None

        self._prev_thumb = thumb
        self._last_sent_ts = now

        if img.width > max_width:
            ratio = max_width / float(img.width)
            resized = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
        else:
            resized = img

        if annotator is not None:
            resized = annotator(resized, mon)

        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=quality, optimize=True)
        return CapturedFrame(
            jpeg_bytes=buf.getvalue(),
            sent_width=resized.width,
            sent_height=resized.height,
            screen_left=mon["left"],
            screen_top=mon["top"],
            screen_width=mon["width"],
            screen_height=mon["height"],
            diff_score=score,
            timestamp=now,
        )

    def capture_region_norm(self, x: int, y: int, w: int, h: int, quality: int = 80) -> CapturedFrame:
        """Zoomed high-res crop from normalized 0..1000 coordinates for tiny text inspection."""
        img, mon = self._grab_pil()
        px = max(0, min(img.width - 1, int(img.width * (x / 1000.0))))
        py = max(0, min(img.height - 1, int(img.height * (y / 1000.0))))
        pw = max(64, int(img.width * (max(20, w) / 1000.0)))
        ph = max(64, int(img.height * (max(20, h) / 1000.0)))
        crop = img.crop((px, py, min(img.width, px + pw), min(img.height, py + ph)))
        if crop.width > 1024:
            r = 1024.0 / crop.width
            crop = crop.resize((1024, max(1, int(crop.height * r))), Image.Resampling.BILINEAR)

        buf = io.BytesIO()
        crop.save(buf, format="JPEG", quality=quality)
        return CapturedFrame(
            jpeg_bytes=buf.getvalue(),
            sent_width=crop.width,
            sent_height=crop.height,
            screen_left=mon["left"],
            screen_top=mon["top"],
            screen_width=mon["width"],
            screen_height=mon["height"],
            diff_score=1.0,
            timestamp=time.monotonic(),
        )
