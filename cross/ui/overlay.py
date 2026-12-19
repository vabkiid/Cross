from __future__ import annotations

import ctypes
from dataclasses import dataclass

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .theme import get_fluent_palette


@dataclass
class GuideReticle:
    x: int
    y: int
    w: int
    h: int
    label: str
    dashed: bool = False


class GuideOverlay(QWidget):
    """
    Frameless, topmost, click-through overlay for Cross Guide Mode reticles & Dry-Run boxes.
    Zero blur, zero heavy animations — flat vector crispness at 120 Hz.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._guides: list[GuideReticle] = []
        self._drive_halo: tuple[int, int] | None = None
        palette = get_fluent_palette("system")
        self._accent = QColor(palette.accent)
        self._warn = QColor(palette.warn)
        self._bg_label = QColor(*palette.notch_bg)
        self._fg_label = QColor(palette.text_primary)

        self._auto_clear = QTimer(self)
        self._auto_clear.setSingleShot(True)
        self._auto_clear.timeout.connect(self.clear_guides)

        self._fit_primary_screen()
        self._enforce_win32_clickthrough()

    def _fit_primary_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    def _enforce_win32_clickthrough(self) -> None:
        try:
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            WS_EX_TRANSPARENT = 0x00000020
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT)
        except Exception:
            pass

    def show_reticle_norm(self, x: int, y: int, w: int, h: int, label: str, dashed: bool = False) -> None:
        self._fit_primary_screen()
        sw = max(1, self.width())
        sh = max(1, self.height())
        rw = max(28, int(sw * (max(10, w) / 1000.0)))
        rh = max(28, int(sh * (max(10, h) / 1000.0)))
        rx = int(sw * (max(0, min(1000, x)) / 1000.0)) - rw // 2
        ry = int(sh * (max(0, min(1000, y)) / 1000.0)) - rh // 2
        self._guides = [GuideReticle(rx, ry, rw, rh, label[:44], dashed=dashed)]
        if not self.isVisible():
            self.show()
        self.update()
        self._auto_clear.start(6500)

    def show_reticle_px(self, x: int, y: int, w: int, h: int, label: str, dashed: bool = False) -> None:
        self._fit_primary_screen()
        geo = self.geometry()
        self._guides = [GuideReticle(x - geo.x(), y - geo.y(), max(24, w), max(24, h), label[:44], dashed=dashed)]
        if not self.isVisible():
            self.show()
        self.update()
        self._auto_clear.start(4500)

    def set_drive_halo(self, active: bool) -> None:
        if not active:
            self._drive_halo = None
            if not self._guides:
                self.hide()
            self.update()
        else:
            if not self.isVisible():
                self.show()
            self.update()

    def clear_guides(self) -> None:
        self._guides.clear()
        self.update()
        if self._drive_halo is None:
            self.hide()

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._guides:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont("Consolas", 10)
        font.setBold(True)
        painter.setFont(font)

        for g in self._guides:
            color = self._warn if g.dashed else self._accent
            pen = QPen(color, 2.0)
            if g.dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            rect = QRect(g.x, g.y, g.w, g.h)

            # Full box subtle border + crisp corner crosshair brackets
            painter.setBrush(QColor(color.red(), color.green(), color.blue(), 18))
            painter.drawRect(rect)

            c = min(14, g.w // 3, g.h // 3)
            solid = QPen(color, 3.0)
            painter.setPen(solid)
            # TL
            painter.drawLine(g.x, g.y, g.x + c, g.y)
            painter.drawLine(g.x, g.y, g.x, g.y + c)
            # TR
            painter.drawLine(g.x + g.w, g.y, g.x + g.w - c, g.y)
            painter.drawLine(g.x + g.w, g.y, g.x + g.w, g.y + c)
            # BL
            painter.drawLine(g.x, g.y + g.h, g.x + c, g.y + g.h)
            painter.drawLine(g.x, g.y + g.h, g.x, g.y + g.h - c)
            # BR
            painter.drawLine(g.x + g.w, g.y + g.h, g.x + g.w - c, g.y + g.h)
            painter.drawLine(g.x + g.w, g.y + g.h, g.x + g.w, g.y + g.h - c)

            # Center Cross tick
            cx = g.x + g.w // 2
            cy = g.y + g.h // 2
            painter.setPen(QPen(color, 1.5))
            painter.drawLine(cx - 5, cy, cx + 5, cy)
            painter.drawLine(cx, cy - 5, cx, cy + 5)

            # Sharp monospace label tag above or below reticle
            if g.label:
                fm = painter.fontMetrics()
                tw = fm.horizontalAdvance(g.label) + 14
                th = fm.height() + 8
                lx = max(6, min(self.width() - tw - 6, g.x))
                ly = g.y - th - 6 if g.y > th + 10 else g.y + g.h + 6
                painter.setPen(QPen(color, 1.0))
                painter.setBrush(self._bg_label)
                painter.drawRect(lx, ly, tw, th)
                painter.setPen(self._fg_label)
                painter.drawText(lx + 7, ly + fm.ascent() + 4, g.label)
