from __future__ import annotations

import json
import re
from dataclasses import dataclass

from PIL import Image

VISION_FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
)


@dataclass(frozen=True)
class VisionTarget:
    left: int
    top: int
    right: int
    bottom: int
    label: str
    model_used: str

    @property
    def center_px(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def box_px(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, max(20, self.right - self.left), max(20, self.bottom - self.top))


def parse_box_2d_json(
    raw_text: str,
    screen_left: int,
    screen_top: int,
    screen_width: int,
    screen_height: int,
) -> tuple[int, int, int, int, str] | None:
    """
    Parses Gemini's native normalized box_2d [ymin, xmin, ymax, xmax] (0..1000)
    into real monitor pixel bounds (left, top, right, bottom, label).
    """
    if not raw_text:
        return None
    cleaned = re.sub(r"```(?:json)?", "", raw_text, flags=re.IGNORECASE).replace("```", "").strip()
    m = re.search(r"(\[.*\]|\{.*\})", cleaned, flags=re.DOTALL)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(1))
    except Exception:
        return None

    item = parsed[0] if isinstance(parsed, list) and parsed else parsed
    if not isinstance(item, dict):
        return None
    box = item.get("box_2d")
    if not isinstance(box, list) or len(box) != 4:
        return None

    try:
        ymin, xmin, ymax, xmax = [max(0, min(1000, float(v))) for v in box]
    except Exception:
        return None
    if xmax <= xmin or ymax <= ymin:
        return None

    left = screen_left + int(round((xmin / 1000.0) * max(1, screen_width)))
    top = screen_top + int(round((ymin / 1000.0) * max(1, screen_height)))
    right = screen_left + int(round((xmax / 1000.0) * max(1, screen_width)))
    bottom = screen_top + int(round((ymax / 1000.0) * max(1, screen_height)))
    label = str(item.get("label") or "").strip()
    return (left, top, right, bottom, label)


class VisionGrounder:
    """
    Sub-pixel visual grounding fallback powered by Gemini Flash's native `box_2d`
    (uses a separate free-tier REST call so it doesn't burn gemini-4-live's 65k TPM cap).
    """

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self._api_key)
        return self._client

    def locate(
        self,
        img: Image.Image,
        target_description: str,
        screen_left: int,
        screen_top: int,
        screen_width: int,
        screen_height: int,
        max_width: int = 1280,
    ) -> VisionTarget | None:
        if not self._api_key:
            return None
        work = img
        if img.width > max_width:
            ratio = max_width / float(img.width)
            work = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)

        prompt = (
            f"Locate the exact UI element on this Windows screenshot matching: {target_description!r}. "
            'Return JSON ONLY with key "box_2d" as [ymin, xmin, ymax, xmax] normalized 0 to 1000, '
            'and "label" with the short element name. Example: [{"box_2d":[450,625,575,850],"label":"Subscribe"}]. '
            "If the element is genuinely NOT visible on screen, return []."
        )
        client = self._ensure_client()
        for model_name in VISION_FALLBACK_MODELS:
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=[work, prompt],
                )
                txt = getattr(resp, "text", "") or ""
                parsed = parse_box_2d_json(txt, screen_left, screen_top, screen_width, screen_height)
                if parsed is not None:
                    l, t, r, b, lbl = parsed
                    return VisionTarget(l, t, r, b, lbl or target_description[:32], model_name)
                if "[]" in txt:
                    return None
            except Exception:
                continue
        return None
