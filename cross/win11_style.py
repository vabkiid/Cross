from __future__ import annotations

import ctypes
import sys

# Windows 11 DWM attributes
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38

DWMWCP_ROUND = 2
DWMSBT_MAINWINDOW = 2       # Mica
DWMSBT_TRANSIENTWINDOW = 3  # Acrylic


def is_windows_light_theme() -> bool:
    """Reads HKCU Personalize\\AppsUseLightTheme (defaults to False/Dark if unavailable)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(val)
    except Exception:
        return False


def get_windows_accent_hex(default: str = "#0067C0") -> str:
    """Reads the user's Windows 11 AccentColor DWORD (ABGR) and returns '#RRGGBB'."""
    if sys.platform != "win32":
        return default
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\DWM",
        ) as key:
            abgr, _ = winreg.QueryValueEx(key, "AccentColor")
            r = abgr & 0xFF
            g = (abgr >> 8) & 0xFF
            b = (abgr >> 16) & 0xFF
            return f"#{r:02X}{g:02X}{b:02X}"
    except Exception:
        return default


def resolve_is_dark(theme_pref: str) -> bool:
    if theme_pref == "dark":
        return True
    if theme_pref == "light":
        return False
    return not is_windows_light_theme()


def apply_win11_backdrop(hwnd: int, dark: bool, acrylic: bool = False) -> None:
    """Applies Win11 native rounded corners + Mica (or Acrylic) via DwmSetWindowAttribute."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        dark_val = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_USE_IMMERSIVE_DARK_MODE,
            ctypes.byref(dark_val),
            ctypes.sizeof(dark_val),
        )
        corner_val = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(corner_val),
            ctypes.sizeof(corner_val),
        )
        backdrop_val = ctypes.c_int(DWMSBT_TRANSIENTWINDOW if acrylic else DWMSBT_MAINWINDOW)
        dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_SYSTEMBACKDROP_TYPE,
            ctypes.byref(backdrop_val),
            ctypes.sizeof(backdrop_val),
        )
    except Exception:
        pass
