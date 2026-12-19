from __future__ import annotations

import asyncio
import io
import re
from dataclasses import dataclass

from PIL import Image


@dataclass(frozen=True)
class OcrMatch:
    text: str
    left: int
    top: int
    right: int
    bottom: int
    score: float

    @property
    def center_px(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def box_px(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, max(16, self.right - self.left), max(16, self.bottom - self.top))


@dataclass(frozen=True)
class OcrLine:
    text: str
    words: list[tuple[str, int, int, int, int]]  # (text, l, t, r, b) in screen pixels


def _normalize(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", s.lower())).strip()


def score_text_match(query: str, candidate: str) -> float:
    q = _normalize(query)
    c = _normalize(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    if c.startswith(q):
        return 0.92 - min(0.15, (len(c) - len(q)) * 0.005)
    if q in c:
        return 0.85 - min(0.20, (len(c) - len(q)) * 0.004)
    q_words = set(q.split())
    c_words = set(c.split())
    if not q_words or not c_words:
        return 0.0
    overlap = len(q_words & c_words) / len(q_words)
    return overlap * 0.72 if overlap >= 0.5 else 0.0


def find_best_ocr_match(
    query: str,
    lines: list[OcrLine],
    min_score: float = 0.55,
) -> OcrMatch | None:
    """Finds the tightest bounding box matching a phrase or word across WinRT OCR lines."""
    q_norm = _normalize(query)
    q_tokens = q_norm.split()
    if not q_tokens:
        return None

    best: OcrMatch | None = None
    for line in lines:
        words = line.words
        if not words:
            continue
        # 1. Sliding window matching exact phrase length (tight button/link box!)
        win = len(q_tokens)
        if win <= len(words):
            for i in range(0, len(words) - win + 1):
                chunk = words[i : i + win]
                chunk_text = " ".join(w[0] for w in chunk)
                sc = score_text_match(query, chunk_text)
                if sc >= min_score:
                    l = min(w[1] for w in chunk)
                    t = min(w[2] for w in chunk)
                    r = max(w[3] for w in chunk)
                    b = max(w[4] for w in chunk)
                    cand = OcrMatch(chunk_text, l, t, r, b, sc)
                    if best is None or cand.score > best.score:
                        best = cand
        # 2. Full-line fallback if query spans partially
        sc_line = score_text_match(query, line.text)
        if sc_line >= max(min_score, 0.70):
            l = min(w[1] for w in words)
            t = min(w[2] for w in words)
            r = max(w[3] for w in words)
            b = max(w[4] for w in words)
            cand = OcrMatch(line.text, l, t, r, b, sc_line - 0.05)
            if best is None or cand.score > best.score:
                best = cand
    return best


async def _recognize_pil_async(img: Image.Image, offset_left: int, offset_top: int) -> list[OcrLine]:
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream.get_output_stream_at(0))
    writer.write_bytes(png_bytes)
    await writer.store_async()
    await writer.flush_async()
    stream.seek(0)

    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        return []
    result = await engine.recognize_async(bitmap)
    out: list[OcrLine] = []
    for line in result.lines:
        words: list[tuple[str, int, int, int, int]] = []
        for wd in line.words:
            rc = wd.bounding_rect
            l = int(round(rc.x)) + offset_left
            t = int(round(rc.y)) + offset_top
            r = int(round(rc.x + rc.width)) + offset_left
            b = int(round(rc.y + rc.height)) + offset_top
            words.append((str(wd.text), l, t, r, b))
        out.append(OcrLine(str(line.text), words))
    return out


def recognize_screen_ocr(img: Image.Image, offset_left: int = 0, offset_top: int = 0) -> list[OcrLine]:
    """Runs Windows 11 native OCR safely from any synchronous worker thread."""
    try:
        return asyncio.run(_recognize_pil_async(img, offset_left, offset_top))
    except Exception:
        return []
