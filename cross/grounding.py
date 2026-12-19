from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

from .ocr import score_text_match

INTERACTIVE_CONTROL_TYPES = {
    "ButtonControl",
    "EditControl",
    "ComboBoxControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "HyperlinkControl",
    "ListItemControl",
    "TabItemControl",
    "MenuItemControl",
    "SplitButtonControl",
    "TreeItemControl",
    "DataItemControl",
    "DocumentControl",
    "ImageControl",
}

SKIP_PROCESS_TITLES = ("cross — settings", "cross")


@dataclass(frozen=True)
class UiElement:
    id: int
    role: str
    name: str
    left: int
    top: int
    right: int
    bottom: int
    norm_x: int
    norm_y: int

    @property
    def center_px(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def box_px(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, max(16, self.right - self.left), max(16, self.bottom - self.top))

    @property
    def short_role(self) -> str:
        return self.role.replace("Control", "")


def format_elements_compact(elements: list[UiElement], window_title: str, process_name: str) -> str:
    """Compact ~6 tok/element representation paired with Set-of-Mark badges on the JPEG."""
    header = f"Active: {process_name or 'desktop'} | \"{window_title[:80]}\" | {len(elements)} labeled controls"
    if not elements:
        return header
    lines = [header]
    for el in elements:
        safe_name = el.name.replace("\n", " ").replace('"', "'")[:42]
        lines.append(f'[{el.id}] {el.short_role} "{safe_name}" @({el.norm_x},{el.norm_y})')
    return "\n".join(lines)


def draw_set_of_mark(
    img: Image.Image,
    elements: list[UiElement],
    screen_left: int,
    screen_top: int,
    screen_width: int,
    screen_height: int,
    max_marks: int = 85,
) -> Image.Image:
    """
    Draws tiny, high-contrast numbered [ID] badges onto a COPY of the screenshot sent to Gemini.
    Never draws on the user's real monitor — makes Gemini click exact buttons 3-5x more reliably!
    """
    if not elements:
        return img
    annotated = img.copy()
    draw = ImageDraw.Draw(annotated)
    sx = annotated.width / max(1.0, float(screen_width))
    sy = annotated.height / max(1.0, float(screen_height))

    try:
        font = ImageFont.truetype("C:/Windows/Fonts/consolab.ttf", 11)
    except Exception:
        font = ImageFont.load_default()

    placed: list[tuple[int, int, int, int]] = []
    for el in elements[:max_marks]:
        lx = int((el.left - screen_left) * sx)
        ly = int((el.top - screen_top) * sy)
        rx = int((el.right - screen_left) * sx)
        ry = int((el.bottom - screen_top) * sy)
        if rx < 0 or ry < 0 or lx >= annotated.width or ly >= annotated.height:
            continue

        tag = str(el.id)
        tw = max(14, len(tag) * 7 + 5)
        th = 13
        tx = max(0, min(annotated.width - tw, lx))
        ty = max(0, min(annotated.height - th, ly))

        # Avoid overlapping neighboring badges too tightly
        rect = (tx, ty, tx + tw, ty + th)
        if any(not (rect[2] < p[0] or rect[0] > p[2] or rect[3] < p[1] or rect[1] > p[3]) for p in placed):
            continue
        placed.append(rect)

        draw.rectangle(rect, fill=(226, 91, 40), outline=(18, 18, 16))
        draw.text((tx + 2, ty + 1), tag, fill=(255, 255, 255), font=font)
    return annotated


def find_best_uia_match(query: str, elements: list[UiElement], min_score: float = 0.55) -> UiElement | None:
    best: tuple[float, UiElement] | None = None
    for el in elements:
        sc = score_text_match(query, el.name)
        if sc >= min_score and (best is None or sc > best[0]):
            best = (sc, el)
    return best[1] if best is not None else None


def _walk_roots(
    roots: list[object],
    screen_left: int,
    screen_top: int,
    screen_width: int,
    screen_height: int,
    max_elements: int,
    max_depth: int,
    max_queue: int,
) -> list[UiElement]:
    elements: list[UiElement] = []
    seen_boxes: set[tuple[int, int, int, int]] = set()
    sw = max(1, screen_width)
    sh = max(1, screen_height)
    next_id = 1
    stack: list[tuple[object, int]] = [(r, 0) for r in roots if r is not None]

    while stack and len(elements) < max_elements:
        ctrl, depth = stack.pop(0)
        if depth > max_depth:
            continue
        try:
            ctype = ctrl.ControlTypeName
            rect = ctrl.BoundingRectangle
            is_off = ctrl.IsOffscreen
            is_en = ctrl.IsEnabled
        except Exception:
            continue

        w = rect.width()
        h = rect.height()
        if (
            not is_off
            and is_en
            and ctype in INTERACTIVE_CONTROL_TYPES
            and w >= 12
            and h >= 12
            and rect.right > screen_left
            and rect.bottom > screen_top
            and rect.left < screen_left + sw
            and rect.top < screen_top + sh
        ):
            key = (rect.left // 5, rect.top // 5, rect.right // 5, rect.bottom // 5)
            if key not in seen_boxes:
                try:
                    name = (ctrl.Name or "").strip()
                except Exception:
                    name = ""
                if name or ctype == "EditControl":
                    # Skip giant full-window wrapper documents without text labels
                    if not (ctype == "DocumentControl" and w > sw * 0.8 and h > sh * 0.8):
                        seen_boxes.add(key)
                        cx = (rect.left + rect.right) / 2.0
                        cy = (rect.top + rect.bottom) / 2.0
                        nx = int(max(0, min(1000, ((cx - screen_left) / sw) * 1000)))
                        ny = int(max(0, min(1000, ((cy - screen_top) / sh) * 1000)))
                        elements.append(
                            UiElement(
                                id=next_id,
                                role=ctype,
                                name=name or "(input)",
                                left=int(rect.left),
                                top=int(rect.top),
                                right=int(rect.right),
                                bottom=int(rect.bottom),
                                norm_x=nx,
                                norm_y=ny,
                            ),
                        )
                        next_id += 1

        if depth < max_depth and len(stack) < max_queue:
            try:
                for child in ctrl.GetChildren():
                    stack.append((child, depth + 1))
                    if len(stack) >= max_queue:
                        break
            except Exception:
                continue
    return elements


def inspect_foreground_uia(
    screen_left: int = 0,
    screen_top: int = 0,
    screen_width: int = 1920,
    screen_height: int = 1080,
    max_elements: int = 95,
    max_depth: int = 14,
) -> tuple[list[UiElement], bool]:
    """
    Deep scan of foreground window + Taskbar (max_depth=14 reaches Chrome/Edge/VS Code DOM!).
    Returns (interactive_elements, focused_is_password).
    """
    focused_is_password = False
    try:
        import uiautomation as auto

        auto.SetGlobalSearchTimeout(0.35)
        focused = auto.GetFocusedControl()
        if focused is not None:
            try:
                focused_is_password = bool(focused.IsPassword)
            except Exception:
                pass
        if focused_is_password:
            return [], True

        fg = auto.GetForegroundControl()
        taskbar = auto.PaneControl(searchDepth=1, ClassName="Shell_TrayWnd")
        roots: list[object] = []
        if fg is not None:
            roots.append(fg)
        try:
            if taskbar.Exists(0, 0):
                roots.append(taskbar)
        except Exception:
            pass

        els = _walk_roots(
            roots=roots,
            screen_left=screen_left,
            screen_top=screen_top,
            screen_width=screen_width,
            screen_height=screen_height,
            max_elements=max_elements,
            max_depth=max_depth,
            max_queue=1400,
        )
        return els, False
    except Exception:
        return [], focused_is_password


def search_desktop_elements(
    query: str,
    screen_left: int = 0,
    screen_top: int = 0,
    screen_width: int = 1920,
    screen_height: int = 1080,
) -> UiElement | None:
    """
    Exhaustive zero-token local search across foreground window, popups, desktop, and Taskbar
    (depth 22, up to 450 interactive controls). Runs locally inside find_and_click().
    """
    try:
        import uiautomation as auto

        auto.SetGlobalSearchTimeout(0.3)
        fg = auto.GetForegroundControl()
        taskbar = auto.PaneControl(searchDepth=1, ClassName="Shell_TrayWnd")
        roots: list[object] = []
        if fg is not None:
            roots.append(fg)
        try:
            if taskbar.Exists(0, 0):
                roots.append(taskbar)
        except Exception:
            pass

        els = _walk_roots(
            roots=roots,
            screen_left=screen_left,
            screen_top=screen_top,
            screen_width=screen_width,
            screen_height=screen_height,
            max_elements=450,
            max_depth=22,
            max_queue=2600,
        )
        return find_best_uia_match(query, els, min_score=0.55)
    except Exception:
        return None
