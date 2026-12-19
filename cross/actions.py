from __future__ import annotations

import ctypes
import subprocess
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Callable

from .config import PermissionLevel
from .grounding import UiElement

COMMON_APPS: dict[str, str] = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "firefox": "firefox.exe",
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "windows explorer": "explorer.exe",
    "file manager": "explorer.exe",
    "my computer": "explorer.exe",
    "this pc": "explorer.exe",
    "files": "explorer.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "powershell": "powershell.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "paint": "mspaint.exe",
    "task manager": "taskmgr.exe",
    "vs code": "code.cmd",
    "vscode": "code.cmd",
}

HIGH_RISK_KEYWORDS = (
    "delete",
    "remove",
    "rm ",
    "format",
    "pay",
    "purchase",
    "checkout",
    "buy now",
    "transfer",
    "send email",
    "send message",
    "wire",
    "shutdown",
    "restart",
    "uninstall",
    "factory reset",
    "regedit",
)


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    message: str
    requires_confirm: bool = False
    risk_level: str = "low"
    target_box: tuple[int, int, int, int] | None = None  # screen px (x, y, w, h)


def classify_risk(tool_name: str, args: dict) -> tuple[str, str] | None:
    """Returns (risk_level: 'medium'|'high', description) if action carries risk, else None."""
    if tool_name == "request_confirmation":
        lvl = str(args.get("risk", "high")).lower()
        norm_lvl = "high" if lvl == "high" else "medium"
        return (norm_lvl, str(args.get("action_summary", "Requested confirmation")))
    if tool_name == "type_text":
        txt = str(args.get("text", "")).lower()
        for kw in ("rm -rf", "del /f", "format ", "remove-item"):
            if kw in txt:
                return ("high", f"Destructive command text: {kw.strip()}")
    if tool_name == "press_keys":
        combo = str(args.get("combo", "")).lower().replace(" ", "")
        if combo in ("ctrl+shift+del", "shift+delete"):
            return ("high", f"System shortcut: {combo}")
        if combo == "alt+f4":
            return ("medium", f"Close window shortcut: {combo}")
    if tool_name == "window_action":
        act = str(args.get("action", "")).lower()
        if act == "close":
            title = str(args.get("window_title") or "active window")
            return ("medium", f"Close window: {title}")
    if tool_name == "open_url":
        url = str(args.get("url", "")).strip().lower()
        if not (url.startswith("http://") or url.startswith("https://")):
            return ("high", f"Blocked non-HTTP URL scheme: {url[:40]}")
    return None


def should_confirm(risk_level: str, permission_level: PermissionLevel) -> bool:
    """Determines whether the user's selected permission tier requires prompting."""
    if permission_level == PermissionLevel.FULL_AUTO:
        return False
    if permission_level == PermissionLevel.CONFIRM_HIGH:
        return risk_level == "high"
    return risk_level in ("medium", "high")


def norm_to_px(
    norm_x: int,
    norm_y: int,
    screen_left: int,
    screen_top: int,
    screen_width: int,
    screen_height: int,
) -> tuple[int, int]:
    nx = max(0, min(1000, int(norm_x)))
    ny = max(0, min(1000, int(norm_y)))
    px = screen_left + int(round((nx / 1000.0) * max(1, screen_width)))
    py = screen_top + int(round((ny / 1000.0) * max(1, screen_height)))
    return px, py


class KillSwitchMonitor:
    """
    System 1 reflex kill switch (< 20 ms, zero LLM wait):
    - Double-Esc within 800 ms aborts immediately.
    - Physical mouse movement (> 30 px) while NOT injecting pauses Drive Mode.
    - Ctrl+Alt+Space global hotkey triggers push-to-talk / toggle.
    """

    def __init__(
        self,
        on_abort: Callable[[str], None],
        on_hotkey: Callable[[], None],
    ) -> None:
        self._on_abort = on_abort
        self._on_hotkey = on_hotkey
        self._last_esc = 0.0
        self._injecting = threading.Event()
        self._drive_active = threading.Event()
        self._last_expected_pos: tuple[int, int] | None = None
        self._last_expected_ts: float = 0.0
        self._kb_listener = None
        self._ms_listener = None
        self._held_mods: set[str] = set()

    def set_drive_active(self, active: bool) -> None:
        if active:
            self._drive_active.set()
        else:
            self._drive_active.clear()
            self._last_expected_pos = None

    def mark_injecting(self, target_pos: tuple[int, int] | None = None) -> None:
        self._injecting.set()
        if target_pos is not None:
            self._last_expected_pos = target_pos
            self._last_expected_ts = time.monotonic()

    def clear_injecting(self) -> None:
        self._injecting.clear()

    def start(self) -> None:
        try:
            from pynput import keyboard, mouse

            def on_press(key):
                name = str(key)
                if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
                    self._held_mods.add("ctrl")
                elif key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
                    self._held_mods.add("alt")
                elif key == keyboard.Key.space and {"ctrl", "alt"}.issubset(self._held_mods):
                    self._on_hotkey()
                elif key == keyboard.Key.esc:
                    now = time.monotonic()
                    if now - self._last_esc <= 0.8:
                        self._last_esc = 0.0
                        self._on_abort("Double-Esc kill switch")
                    else:
                        self._last_esc = now
                return True

            def on_release(key):
                if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
                    self._held_mods.discard("ctrl")
                elif key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
                    self._held_mods.discard("alt")
                return True

            def on_move(x, y):
                if not self._drive_active.is_set() or self._injecting.is_set():
                    return True
                if self._last_expected_pos is not None:
                    # Only treat mouse motion as an override abort for 2.5s right after an injected move
                    if time.monotonic() - self._last_expected_ts > 2.5:
                        self._last_expected_pos = None
                        return True
                    dx = abs(x - self._last_expected_pos[0])
                    dy = abs(y - self._last_expected_pos[1])
                    if dx > 35 or dy > 35:
                        self._last_expected_pos = None
                        self._on_abort("User moved mouse — handed back control")
                return True

            self._kb_listener = keyboard.Listener(on_press=on_press, on_release=on_release)
            self._ms_listener = mouse.Listener(on_move=on_move)
            self._kb_listener.daemon = True
            self._ms_listener.daemon = True
            self._kb_listener.start()
            self._ms_listener.start()
        except Exception:
            pass

    def stop(self) -> None:
        for listener in (self._kb_listener, self._ms_listener):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
        self._kb_listener = None
        self._ms_listener = None


class DesktopExecutor:
    """Executes safe OS events via pynput/UIA with strict Mode & Safety Gate checks."""

    def __init__(self, kill_switch: KillSwitchMonitor) -> None:
        self.kill_switch = kill_switch
        self._mouse = None
        self._keyboard = None

    def _ensure_controllers(self) -> None:
        if self._mouse is None or self._keyboard is None:
            from pynput.keyboard import Controller as KbCtrl
            from pynput.mouse import Controller as MsCtrl

            self._mouse = MsCtrl()
            self._keyboard = KbCtrl()

    def execute(
        self,
        tool_name: str,
        args: dict,
        permission_level: PermissionLevel = PermissionLevel.FULL_AUTO,
        elements: list[UiElement] | None = None,
        screen_bounds: tuple[int, int, int, int] = (0, 0, 1920, 1080),
        bypass_confirm: bool = False,
    ) -> ActionResult:
        # Hard-block non-HTTP URL schemes regardless of permission tier
        if tool_name == "open_url":
            url = str(args.get("url", "")).strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                return ActionResult(ok=False, message="Only http:// and https:// URLs allowed.")

        if tool_name == "copy_to_clipboard":
            text = str(args.get("text", ""))
            if not text:
                return ActionResult(ok=False, message="Nothing to copy.")
            ok = set_windows_clipboard(text)
            return ActionResult(
                ok=ok,
                message=f"Copied {len(text)} chars to clipboard" if ok else "Failed to access clipboard",
            )

        if not bypass_confirm:
            risk = classify_risk(tool_name, args)
            if risk is not None and should_confirm(risk[0], permission_level):
                return ActionResult(
                    ok=False,
                    message=risk[1],
                    requires_confirm=True,
                    risk_level=risk[0],
                )

        els = elements or []
        s_left, s_top, s_w, s_h = screen_bounds

        if tool_name == "click_element":
            eid = int(args.get("id", -1))
            el = next((e for e in els if e.id == eid), None)
            if el is None:
                return ActionResult(ok=False, message=f"Element ID {eid} not found in latest screen.")
            cx, cy = el.center_px
            box = (el.left, el.top, max(16, el.right - el.left), max(16, el.bottom - el.top))
            self._click_px(cx, cy, str(args.get("button", "left")), bool(args.get("double", False)))
            return ActionResult(ok=True, message=f'Clicked [{el.id}] "{el.name}"', target_box=box)

        if tool_name == "click_xy":
            px, py = norm_to_px(args.get("x", 500), args.get("y", 500), s_left, s_top, s_w, s_h)
            box = (px - 18, py - 18, 36, 36)
            self._click_px(px, py, str(args.get("button", "left")), bool(args.get("double", False)))
            return ActionResult(ok=True, message=f"Clicked ({px}, {py})", target_box=box)

        if tool_name == "type_text":
            text = str(args.get("text", ""))
            submit = bool(args.get("submit", False))
            self._type_text(text, submit)
            return ActionResult(ok=True, message=f'Typed "{text[:40]}"')

        if tool_name == "press_keys":
            combo = str(args.get("combo", "")).strip().lower()
            self._press_combo(combo)
            return ActionResult(ok=True, message=f"Pressed {combo}")

        if tool_name == "scroll":
            direction = str(args.get("direction", "down")).lower()
            amount = max(1, min(10, int(args.get("amount", 4))))
            px, py = norm_to_px(args.get("x", 500), args.get("y", 500), s_left, s_top, s_w, s_h)
            self._scroll_px(px, py, direction, amount)
            return ActionResult(ok=True, message=f"Scrolled {direction} x{amount}")

        if tool_name == "open_app":
            raw = str(args.get("name", "")).strip().lower()
            target = COMMON_APPS.get(raw)
            if target is None:
                if "explorer" in raw or "file" in raw:
                    target = "explorer.exe"
                elif "chrome" in raw:
                    target = "chrome.exe"
                elif "edge" in raw:
                    target = "msedge.exe"
                elif "note" in raw:
                    target = "notepad.exe"
                elif "calc" in raw:
                    target = "calc.exe"
                elif "setting" in raw:
                    target = "ms-settings:"
            if target is None:
                return ActionResult(ok=False, message=f"Unknown app shortcut '{raw}'. Try Start menu via press_keys('win').")
            if target.startswith("ms-"):
                ctypes.windll.shell32.ShellExecuteW(None, "open", target, None, None, 1)
            else:
                subprocess.Popen([target], shell=False)
            return ActionResult(ok=True, message=f"Opened {raw}")

        if tool_name == "open_url":
            url = str(args.get("url", "")).strip()
            webbrowser.open(url)
            return ActionResult(ok=True, message=f"Opened {url[:50]}")

        if tool_name == "window_action":
            act = str(args.get("action", "")).strip().lower()
            title_query = str(args.get("window_title") or "").strip()
            return perform_window_action(act, title_query)

        return ActionResult(ok=False, message=f"Unsupported action: {tool_name}")

    def click_exact_px(self, px: int, py: int, button: str = "left", double: bool = False) -> None:
        """Public helper used by 3-tier find_and_click (UIA / OCR / box_2d)."""
        self._click_px(px, py, button, double)

    def drag_exact_px(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        steps: int = 18,
        duration_s: float = 0.24,
    ) -> None:
        """Smooth interpolated mouse drag (keeps kill-switch injecting flag active throughout)."""
        from pynput.mouse import Button

        self._ensure_controllers()
        safe_steps = max(4, min(40, steps))
        step_sleep = max(0.006, duration_s / safe_steps)
        self.kill_switch.mark_injecting((start_x, start_y))
        try:
            self._mouse.position = (start_x, start_y)
            time.sleep(0.04)
            self._mouse.press(Button.left)
            time.sleep(0.05)
            for i in range(1, safe_steps + 1):
                t = i / safe_steps
                nx = int(round(start_x + (end_x - start_x) * t))
                ny = int(round(start_y + (end_y - start_y) * t))
                self.kill_switch.mark_injecting((nx, ny))
                self._mouse.position = (nx, ny)
                time.sleep(step_sleep)
            time.sleep(0.05)
            self._mouse.release(Button.left)
            self.kill_switch.mark_injecting((end_x, end_y))
        finally:
            time.sleep(0.08)
            self.kill_switch.clear_injecting()

    def _click_px(self, px: int, py: int, button: str, double: bool) -> None:
        from pynput.mouse import Button

        self._ensure_controllers()
        btn = Button.right if button.lower() == "right" else Button.left
        self.kill_switch.mark_injecting((px, py))
        try:
            self._mouse.position = (px, py)
            time.sleep(0.025)
            self._mouse.click(btn, 2 if double else 1)
        finally:
            time.sleep(0.06)
            self.kill_switch.clear_injecting()

    def _type_text(self, text: str, submit: bool) -> None:
        from pynput.keyboard import Key

        self._ensure_controllers()
        self.kill_switch.mark_injecting()
        try:
            # Use clipboard paste for long strings or non-ASCII/emoji so zero chars drop
            if len(text) > 40 or any(ord(ch) > 127 for ch in text):
                prev = get_windows_clipboard()
                if set_windows_clipboard(text):
                    self._press_combo("ctrl+v")
                    time.sleep(0.06)
                    if prev is not None:
                        set_windows_clipboard(prev)
                else:
                    self._keyboard.type(text)
            else:
                self._keyboard.type(text)
            if submit:
                time.sleep(0.03)
                self._keyboard.press(Key.enter)
                self._keyboard.release(Key.enter)
        finally:
            self.kill_switch.clear_injecting()

    def _press_combo(self, combo: str) -> None:
        from pynput.keyboard import Key

        self._ensure_controllers()
        key_map = {
            "ctrl": Key.ctrl,
            "control": Key.ctrl,
            "alt": Key.alt,
            "shift": Key.shift,
            "win": Key.cmd,
            "enter": Key.enter,
            "return": Key.enter,
            "esc": Key.esc,
            "escape": Key.esc,
            "tab": Key.tab,
            "space": Key.space,
            "backspace": Key.backspace,
            "delete": Key.delete,
            "del": Key.delete,
            "up": Key.up,
            "down": Key.down,
            "left": Key.left,
            "right": Key.right,
        }
        parts = [p.strip() for p in combo.split("+") if p.strip()]
        keys = [key_map.get(p, p) for p in parts]
        self.kill_switch.mark_injecting()
        try:
            for k in keys:
                self._keyboard.press(k)
            for k in reversed(keys):
                self._keyboard.release(k)
        finally:
            self.kill_switch.clear_injecting()

    def _scroll_px(self, px: int, py: int, direction: str, amount: int) -> None:
        self._ensure_controllers()
        dy = amount if direction == "up" else -amount
        self.kill_switch.mark_injecting((px, py))
        try:
            self._mouse.position = (px, py)
            self._mouse.scroll(0, dy)
        finally:
            time.sleep(0.05)
            self.kill_switch.clear_injecting()


def set_windows_clipboard(text: str) -> bool:
    """Writes Unicode text cleanly to the Windows clipboard using Win32 API (zero extra deps)."""
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        encoded = (text + "\0").encode("utf-16-le")
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    except Exception:
        return False
    finally:
        user32.CloseClipboard()


def get_windows_clipboard() -> str | None:
    """Reads Unicode text from the Windows clipboard (returns None if non-text or unavailable)."""
    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        user32.CloseClipboard()


def compute_drag_points(
    start: tuple[int, int],
    end: tuple[int, int],
    steps: int = 18,
) -> list[tuple[int, int]]:
    safe_steps = max(2, steps)
    return [
        (
            int(round(start[0] + (end[0] - start[0]) * (i / safe_steps))),
            int(round(start[1] + (end[1] - start[1]) * (i / safe_steps))),
        )
        for i in range(safe_steps + 1)
    ]


def list_visible_windows() -> list[tuple[int, str]]:
    """Lists real top-level visible app windows (excludes empty titles and Cross overlay)."""
    import ctypes.wintypes

    user32 = ctypes.windll.user32
    results: list[tuple[int, str]] = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = (buf.value or "").strip()
        if not title or title.lower() in ("cross", "program manager"):
            return True
        results.append((int(hwnd), title))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return results


def find_window_hwnd(title_query: str) -> tuple[int, str] | None:
    """Matches a window by title substring (or falls back to the active foreground window)."""
    user32 = ctypes.windll.user32
    q = title_query.strip().lower()
    if q:
        windows = list_visible_windows()
        exact = next(((h, t) for h, t in windows if t.lower() == q), None)
        if exact:
            return exact
        sub = next(((h, t) for h, t in windows if q in t.lower()), None)
        if sub:
            return sub
        tokens = [tok for tok in q.split() if len(tok) >= 2]
        if tokens:
            scored = [
                (sum(1 for tok in tokens if tok in t.lower()), h, t)
                for h, t in windows
            ]
            scored.sort(key=lambda item: item[0], reverse=True)
            if scored and scored[0][0] > 0:
                return (scored[0][1], scored[0][2])
        return None

    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return (hwnd, (buf.value or "active window").strip())


def compute_snap_rect(
    work_area: tuple[int, int, int, int],
    side: str,
) -> tuple[int, int, int, int]:
    """Returns (x, y, width, height) for left/right half of the monitor work area."""
    left, top, right, bottom = work_area
    w = max(1, right - left)
    h = max(1, bottom - top)
    half = w // 2
    if side == "left":
        return (left, top, half, h)
    return (left + half, top, w - half, h)


def perform_window_action(action: str, window_title: str = "") -> ActionResult:
    """Direct Win32 ShowWindow/SetForegroundWindow/MoveWindow control — zero pixel guessing."""
    import ctypes.wintypes

    if action == "list":
        titles = [t for _, t in list_visible_windows()]
        return ActionResult(ok=True, message=f"Open windows: {', '.join(titles[:15]) or 'none'}")

    match = find_window_hwnd(window_title)
    if match is None:
        return ActionResult(ok=False, message=f"Window '{window_title or 'active'}' not found.")
    hwnd, title = match
    user32 = ctypes.windll.user32

    SW_MAXIMIZE = 3
    SW_MINIMIZE = 6
    SW_RESTORE = 9
    WM_CLOSE = 0x0010
    SPI_GETWORKAREA = 0x0030

    if action == "maximize":
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
        user32.SetForegroundWindow(hwnd)
        return ActionResult(ok=True, message=f"Maximized '{title}'")
    if action == "minimize":
        user32.ShowWindow(hwnd, SW_MINIMIZE)
        return ActionResult(ok=True, message=f"Minimized '{title}'")
    if action == "restore":
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return ActionResult(ok=True, message=f"Restored '{title}'")
    if action == "focus":
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return ActionResult(ok=True, message=f"Focused '{title}'")
    if action == "close":
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        return ActionResult(ok=True, message=f"Closed '{title}'")
    if action in ("snap_left", "snap_right"):
        rect = ctypes.wintypes.RECT()
        user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0)
        x, y, w, h = compute_snap_rect((rect.left, rect.top, rect.right, rect.bottom), "left" if action == "snap_left" else "right")
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.MoveWindow(hwnd, x, y, w, h, True)
        user32.SetForegroundWindow(hwnd)
        return ActionResult(ok=True, message=f"Snapped '{title}' {action.split('_')[1]}")
    return ActionResult(ok=False, message=f"Unknown window action '{action}'.")
