from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
from dataclasses import dataclass

DEFAULT_SENSITIVE_PROCESSES = (
    "1password",
    "bitwarden",
    "keepass",
    "keepassxc",
    "lastpass",
    "dashlane",
    "enpass",
    "protonpass",
    "credentialuibroker",
    "consent",  # Windows UAC prompt
)

DEFAULT_SENSITIVE_TITLES = (
    "password",
    "passcode",
    "enter pin",
    "one-time password",
    "otp verification",
    "netbanking",
    "internet banking",
    "upi pin",
    "card number",
    "cvv",
    "windows security",
    "sign in - google accounts",
    "bitwarden",
    "1password",
    "keepass",
)


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    process_name: str


def get_foreground_window_info() -> WindowInfo:
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return WindowInfo(0, "", "")

        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""

        pid = ctypes.wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
            if handle:
                try:
                    pbuf = ctypes.create_unicode_buffer(512)
                    size = ctypes.wintypes.DWORD(512)
                    if kernel32.QueryFullProcessImageNameW(handle, 0, pbuf, ctypes.byref(size)):
                        proc_name = os.path.basename(pbuf.value)
                finally:
                    kernel32.CloseHandle(handle)
        return WindowInfo(int(hwnd), title, proc_name)
    except Exception:
        return WindowInfo(0, "", "")


def check_privacy_block(
    title: str,
    process_name: str,
    extra_terms: list[str] | None = None,
    focused_is_password: bool = False,
) -> str | None:
    """Returns a short reason string if screen capture must auto-pause, else None."""
    if focused_is_password:
        return "Password field focused"

    proc_l = process_name.lower()
    title_l = title.lower()

    for p in DEFAULT_SENSITIVE_PROCESSES:
        if p in proc_l:
            return f"Sensitive app: {process_name}"

    for t in DEFAULT_SENSITIVE_TITLES:
        if t in title_l:
            return f"Sensitive window: {t}"

    for term in extra_terms or ():
        clean = term.strip().lower()
        if clean and (clean in title_l or clean in proc_l):
            return f"Blocked term: {clean}"

    return None
