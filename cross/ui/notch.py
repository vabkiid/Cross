from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..config import PermissionLevel
from .theme import FluentPalette, get_fluent_palette


def compute_notch_geometry(screen_geo: QRect, width: int, height: int) -> QRect:
    """Centers the notch flush against the top edge of the active screen."""
    x = screen_geo.x() + (screen_geo.width() - width) // 2
    y = screen_geo.y()
    return QRect(x, y, width, height)


class WaveformTicksWidget(QWidget):
    """Lightweight 5-bar native painted voice indicator (zero blur/glow)."""

    def __init__(self, color_hex: str) -> None:
        super().__init__()
        self.setFixedSize(28, 16)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._color = QColor(color_hex)
        self._level = 0.0
        self._phase = 0.0

    def set_level(self, level: float, color_hex: str, phase: float) -> None:
        self._level = max(0.0, min(1.0, level))
        self._color = QColor(color_hex)
        self._phase = phase
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        weights = (0.45, 0.85, 1.0, 0.78, 0.42)
        cy = self.height() / 2.0
        bar_w = 3
        gap = 3
        total_w = len(weights) * bar_w + (len(weights) - 1) * gap
        start_x = (self.width() - total_w) / 2.0
        import math

        for i, w in enumerate(weights):
            osc = 0.55 + 0.45 * math.sin(self._phase + i * 0.9)
            h = max(3.0, min(14.0, 3.0 + 11.0 * self._level * w * osc))
            x = start_x + i * (bar_w + gap)
            p.drawRoundedRect(int(x), int(cy - h / 2.0), bar_w, int(h), 1.5, 1.5)


class CrossNotchWindow(QWidget):
    """
    Top-center Windows 11 Dynamic Notch overlay:
    - Collapsed (164 x 30): unobtrusive flush top pill with status dot, waveform ticks, mode tag.
    - Expanded (420 x 86 / 108): smooth OutCubic reveal on hover, wake, speaking, or confirmation.
    - Never steals keyboard focus from your active app or borderless game.
    """

    COLLAPSED_W = 164
    COLLAPSED_H = 30
    EXPANDED_W = 508
    EXPANDED_H = 88
    ALARM_H = 128
    CONFIRM_H = 108

    def __init__(
        self,
        on_open_settings,
        on_permission_select,
        on_sleep_toggle,
        on_confirm,
        on_copy_last=None,
        on_set_alarm=None,
        on_dismiss_alarm=None,
        on_snooze_alarm=None,
    ) -> None:
        super().__init__()
        self._on_open_settings = on_open_settings
        self._on_permission_select = on_permission_select
        self._on_sleep_toggle = on_sleep_toggle
        self._on_confirm = on_confirm
        self._on_copy_last = on_copy_last
        self._on_set_alarm = on_set_alarm
        self._on_dismiss_alarm = on_dismiss_alarm
        self._on_snooze_alarm = on_snooze_alarm

        self._palette: FluentPalette = get_fluent_palette("system")
        self._expanded = False
        self._hovered = False
        self._pinned_open = False
        self._confirm_active = False
        self._alarm_drawer_open = False
        self._alarm_ringing = False
        self._awake = False
        self._speaking = False
        self._privacy_reason = ""
        self._perm = PermissionLevel.FULL_AUTO
        self._mic_level = 0.0
        self._out_level = 0.0
        self._phase = 0.0
        self._tpm_used = 0
        self._tpm_cap = 65_000

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._anim = QPropertyAnimation(self, b"geometry", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(45)
        self._wave_timer.timeout.connect(self._tick_wave)
        self._wave_timer.start()

        self._collapse_delay = QTimer(self)
        self._collapse_delay.setSingleShot(True)
        self._collapse_delay.timeout.connect(self._maybe_collapse)

        self._build_ui()
        self.apply_theme("system")
        self._snap_to_size(self.COLLAPSED_W, self.COLLAPSED_H)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 4, 14, 8)
        outer.setSpacing(6)

        # Top row (always visible in collapsed pill)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.status_dot = QLabel("●")
        self.status_dot.setFixedWidth(12)
        self.status_dot.setStyleSheet("background: transparent; font-size: 11px;")
        top.addWidget(self.status_dot)

        self.brand_lbl = QLabel("Cross")
        self.brand_lbl.setFont(QFont("Segoe UI Variable Text", 9, QFont.Weight.DemiBold))
        self.brand_lbl.setStyleSheet("background: transparent;")
        top.addWidget(self.brand_lbl)

        self.wave = WaveformTicksWidget(self._palette.text_tertiary)
        top.addWidget(self.wave)

        top.addStretch(1)

        self.tpm_lbl = QLabel("0 TPM")
        self.tpm_lbl.setFont(QFont("Cascadia Mono", 8))
        self.tpm_lbl.setStyleSheet("background: transparent;")
        self.tpm_lbl.hide()
        top.addWidget(self.tpm_lbl)

        self.mode_badge = QLabel("A")
        self.mode_badge.setFont(QFont("Cascadia Mono", 8, QFont.Weight.Bold))
        self.mode_badge.setStyleSheet("background: transparent;")
        top.addWidget(self.mode_badge)

        outer.addLayout(top)

        # Expandable body (shown only when expanded)
        self.body = QWidget()
        self.body.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        body_lay = QVBoxLayout(self.body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(6)

        self.caption_lbl = QLabel('Listening locally for "Cross" · 0 TPM')
        self.caption_lbl.setFont(QFont("Segoe UI Variable Text", 9))
        self.caption_lbl.setStyleSheet("background: transparent;")
        body_lay.addWidget(self.caption_lbl)

        # Controls row
        self.ctrl_row = QWidget()
        self.ctrl_row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        cr = QHBoxLayout(self.ctrl_row)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.setSpacing(4)

        self.perm_btns: dict[PermissionLevel, QPushButton] = {}
        for lvl, title in (
            (PermissionLevel.CONFIRM_MEDIUM, "Med"),
            (PermissionLevel.CONFIRM_HIGH, "High"),
            (PermissionLevel.FULL_AUTO, "Auto"),
        ):
            b = QPushButton(title)
            b.setFixedHeight(22)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(lambda _=False, tl=lvl: self._on_permission_select(tl))
            self.perm_btns[lvl] = b
            cr.addWidget(b)

        cr.addStretch(1)

        self.alarm_btn = QPushButton("Alarm")
        self.alarm_btn.setFixedHeight(22)
        self.alarm_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.alarm_btn.clicked.connect(self._toggle_alarm_drawer)
        cr.addWidget(self.alarm_btn)

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setFixedHeight(22)
        self.copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_btn.clicked.connect(lambda: self._on_copy_last() if self._on_copy_last else None)
        cr.addWidget(self.copy_btn)

        self.sleep_btn = QPushButton("Wake")
        self.sleep_btn.setFixedHeight(22)
        self.sleep_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sleep_btn.clicked.connect(self._on_sleep_toggle)
        cr.addWidget(self.sleep_btn)

        self.gear_btn = QPushButton("Settings")
        self.gear_btn.setFixedHeight(22)
        self.gear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.gear_btn.clicked.connect(self._on_open_settings)
        cr.addWidget(self.gear_btn)

        body_lay.addWidget(self.ctrl_row)

        # Inline confirm strip (replaces controls during risky action)
        self.confirm_row = QWidget()
        self.confirm_row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        cf = QHBoxLayout(self.confirm_row)
        cf.setContentsMargins(0, 0, 0, 0)
        cf.setSpacing(6)
        allow_btn = QPushButton("Allow")
        allow_btn.setFixedHeight(24)
        allow_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        allow_btn.clicked.connect(lambda: self._resolve_confirm(True))
        deny_btn = QPushButton("Deny")
        deny_btn.setFixedHeight(24)
        deny_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        deny_btn.clicked.connect(lambda: self._resolve_confirm(False))
        cf.addWidget(allow_btn, 1)
        cf.addWidget(deny_btn, 1)
        self.confirm_row.hide()
        body_lay.addWidget(self.confirm_row)

        # Inline Alarm setter drawer (toggled ONLY by clicking "Alarm")
        self.alarm_drawer = QWidget()
        self.alarm_drawer.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        ad = QHBoxLayout(self.alarm_drawer)
        ad.setContentsMargins(0, 2, 0, 0)
        ad.setSpacing(6)
        self.alarm_time_in = QLineEdit()
        self.alarm_time_in.setPlaceholderText("7:00 am / in 10m")
        self.alarm_time_in.setFixedHeight(24)
        self.alarm_time_in.returnPressed.connect(self._submit_alarm)
        self.alarm_label_in = QLineEdit()
        self.alarm_label_in.setPlaceholderText("Label (e.g. Wake up)")
        self.alarm_label_in.setFixedHeight(24)
        self.alarm_label_in.returnPressed.connect(self._submit_alarm)
        self.alarm_set_btn = QPushButton("Set")
        self.alarm_set_btn.setFixedHeight(24)
        self.alarm_set_btn.clicked.connect(self._submit_alarm)
        ad.addWidget(self.alarm_time_in, 1)
        ad.addWidget(self.alarm_label_in, 1)
        ad.addWidget(self.alarm_set_btn)
        self.alarm_drawer.hide()
        body_lay.addWidget(self.alarm_drawer)

        # Inline Alarm ringing bar (Dismiss / Snooze 5m)
        self.ring_row = QWidget()
        self.ring_row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        rr = QHBoxLayout(self.ring_row)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.setSpacing(6)
        self.dismiss_btn = QPushButton("Dismiss")
        self.dismiss_btn.setFixedHeight(26)
        self.dismiss_btn.clicked.connect(self._do_dismiss)
        self.snooze_btn = QPushButton("Snooze 5m")
        self.snooze_btn.setFixedHeight(26)
        self.snooze_btn.clicked.connect(self._do_snooze)
        rr.addWidget(self.dismiss_btn, 1)
        rr.addWidget(self.snooze_btn, 1)
        self.ring_row.hide()
        body_lay.addWidget(self.ring_row)

        self.body.hide()
        outer.addWidget(self.body)

    def apply_theme(self, theme_pref: str) -> None:
        self._palette = get_fluent_palette(theme_pref)
        p = self._palette
        self.brand_lbl.setStyleSheet(f"color: {p.text_primary}; background: transparent;")
        self.caption_lbl.setStyleSheet(f"color: {p.text_secondary}; background: transparent;")
        self.tpm_lbl.setStyleSheet(f"color: {p.text_tertiary}; background: transparent;")
        self.mode_badge.setStyleSheet(f"color: {p.text_secondary}; background: transparent;")
        self._style_buttons()
        self._refresh_dot()
        self.update()

    def _style_buttons(self) -> None:
        p = self._palette
        base_btn = (
            f"QPushButton {{ background: {'rgba(255,255,255,20)' if p.is_dark else 'rgba(0,0,0,10)'}; "
            f"color: {p.text_primary}; border: 1px solid {p.border_strong}; border-radius: 5px; "
            f"padding: 1px 8px; font-size: 11px; }}"
            f"QPushButton:hover {{ background: {'rgba(255,255,255,34)' if p.is_dark else 'rgba(0,0,0,18)'}; }}"
        )
        active_btn = (
            f"QPushButton {{ background: {p.accent}; color: {p.accent_text}; "
            f"border: 1px solid {p.accent}; border-radius: 5px; padding: 1px 8px; font-size: 11px; font-weight: 600; }}"
        )
        for lvl, b in self.perm_btns.items():
            b.setStyleSheet(active_btn if lvl == self._perm else base_btn)
        self.alarm_btn.setStyleSheet(active_btn if (self._alarm_drawer_open or self._alarm_ringing) else base_btn)
        self.alarm_set_btn.setStyleSheet(active_btn)
        self.dismiss_btn.setStyleSheet(active_btn)
        self.snooze_btn.setStyleSheet(base_btn)
        self.copy_btn.setStyleSheet(base_btn)
        self.sleep_btn.setStyleSheet(base_btn)
        self.gear_btn.setStyleSheet(base_btn)
        in_style = (
            f"QLineEdit {{ background: {'rgba(255,255,255,16)' if p.is_dark else 'rgba(0,0,0,8)'}; "
            f"color: {p.text_primary}; border: 1px solid {p.border_strong}; border-radius: 4px; "
            f"padding: 2px 6px; font-size: 11px; }}"
        )
        self.alarm_time_in.setStyleSheet(in_style)
        self.alarm_label_in.setStyleSheet(in_style)

    def _status_color(self) -> str:
        p = self._palette
        if self._alarm_ringing:
            return p.danger
        if self._confirm_active or self._privacy_reason:
            return p.warn
        if self._speaking:
            return p.accent
        if self._awake:
            return p.good
        return p.text_tertiary

    def _refresh_dot(self) -> None:
        self.status_dot.setStyleSheet(f"color: {self._status_color()}; background: transparent; font-size: 10px;")

    def _snap_to_size(self, w: int, h: int) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(compute_notch_geometry(screen.geometry(), w, h))

    def _animate_to(self, expand: bool, height: int | None = None) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        tw = self.EXPANDED_W if expand else self.COLLAPSED_W
        th = (height if height is not None else self.EXPANDED_H) if expand else self.COLLAPSED_H
        target = compute_notch_geometry(screen.geometry(), tw, th)
        self._expanded = expand
        self.body.setVisible(expand)
        self.tpm_lbl.setVisible(expand)
        self._anim.stop()
        self._anim.setStartValue(self.geometry())
        self._anim.setEndValue(target)
        self._anim.start()

    def _maybe_collapse(self) -> None:
        if (
            not self._hovered
            and not self._pinned_open
            and not self._confirm_active
            and not self._privacy_reason
            and not self._alarm_drawer_open
            and not self._alarm_ringing
        ):
            self._animate_to(False)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._collapse_delay.stop()
        if not self._expanded:
            h = self.ALARM_H if self._alarm_drawer_open else (self.CONFIRM_H if (self._confirm_active or self._alarm_ringing) else self.EXPANDED_H)
            self._animate_to(True, h)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._collapse_delay.start(650)
        super().leaveEvent(event)

    def _tick_wave(self) -> None:
        self._phase += 0.42
        lvl = self._out_level if self._speaking else (self._mic_level if self._awake else 0.0)
        self.wave.set_level(lvl, self._status_color(), self._phase)

    def set_mic_level(self, level: float) -> None:
        self._mic_level = level

    def set_out_level(self, level: float) -> None:
        self._out_level = level
        now_speaking = level > 0.04
        if now_speaking != self._speaking:
            self._speaking = now_speaking
            self._refresh_dot()
            if now_speaking:
                self._pinned_open = True
                if not self._expanded:
                    self._animate_to(True)
            else:
                self._pinned_open = self._awake
                self._collapse_delay.start(1800)

    def set_awake(self, awake: bool) -> None:
        self._awake = awake
        self.sleep_btn.setText("Sleep" if awake else "Wake")
        self._refresh_dot()
        if awake:
            self._pinned_open = True
            self._animate_to(True)
        else:
            self._pinned_open = False
            self._collapse_delay.start(1400)

    def set_caption(self, text: str) -> None:
        clean = text.replace("\n", " ").strip()
        if len(clean) > 58:
            clean = clean[:57] + "…"
        self.caption_lbl.setText(clean)

    def set_tpm(self, used: int, cap: int, throttled: bool) -> None:
        self._tpm_used = used
        self._tpm_cap = cap
        k = used / 1000.0
        self.tpm_lbl.setText(f"{k:.1f}k/65k" + ("!" if throttled else ""))

    def set_permission_level(self, level: PermissionLevel) -> None:
        self._perm = level
        tag = {
            PermissionLevel.CONFIRM_MEDIUM: "M",
            PermissionLevel.CONFIRM_HIGH: "H",
            PermissionLevel.FULL_AUTO: "A",
        }[level]
        self.mode_badge.setText(tag)
        self._style_buttons()

    def set_privacy(self, reason: str) -> None:
        self._privacy_reason = reason
        self._refresh_dot()
        if reason:
            self.set_caption(f"Privacy pause · {reason}")
            self._animate_to(True)
        else:
            self._collapse_delay.start(900)

    def show_confirm(self, summary: str, risk: str) -> None:
        self._confirm_active = True
        self.ctrl_row.hide()
        self.confirm_row.show()
        self.set_caption(f"{risk.upper()}: {summary}")
        self._refresh_dot()
        self._animate_to(True, self.CONFIRM_H)

    def _resolve_confirm(self, approved: bool) -> None:
        self._confirm_active = False
        self.confirm_row.hide()
        self.ctrl_row.show()
        self._on_confirm(approved)
        self._refresh_dot()
        self._collapse_delay.start(800)

    def _toggle_alarm_drawer(self) -> None:
        self._alarm_drawer_open = not self._alarm_drawer_open
        self.alarm_drawer.setVisible(self._alarm_drawer_open)
        self._style_buttons()
        if self._alarm_drawer_open:
            # Temporarily allow focus on the alarm input box so the user can type a time cleanly
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
            self._animate_to(True, self.ALARM_H)
            self.activateWindow()
            self.alarm_time_in.setFocus()
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self._animate_to(True, self.EXPANDED_H)

    def _submit_alarm(self) -> None:
        spec = self.alarm_time_in.text().strip()
        lbl = self.alarm_label_in.text().strip() or "Wake up"
        if not spec or not self._on_set_alarm:
            return
        ok, msg = self._on_set_alarm(spec, lbl)
        self.set_caption(msg)
        if ok:
            self.alarm_time_in.clear()
            self.alarm_label_in.clear()
            self._alarm_drawer_open = False
            self.alarm_drawer.hide()
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self._style_buttons()
            self._animate_to(True, self.EXPANDED_H)

    def show_alarm_ringing(self, time_label: str, label: str) -> None:
        self._alarm_ringing = True
        self._alarm_drawer_open = False
        self.alarm_drawer.hide()
        self.ctrl_row.hide()
        self.confirm_row.hide()
        self.ring_row.show()
        self.set_caption(f"ALARM {time_label} · {label}")
        self._refresh_dot()
        self._style_buttons()
        self._animate_to(True, self.CONFIRM_H)

    def clear_alarm_ringing(self) -> None:
        self._alarm_ringing = False
        self.ring_row.hide()
        self.ctrl_row.show()
        self._refresh_dot()
        self._style_buttons()
        self._collapse_delay.start(800)

    def _do_dismiss(self) -> None:
        if self._on_dismiss_alarm:
            self._on_dismiss_alarm()
        self.clear_alarm_ringing()

    def _do_snooze(self) -> None:
        if self._on_snooze_alarm:
            self._on_snooze_alarm(5)
        self.clear_alarm_ringing()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        r = 14.0

        # Flush top-edge notch: square top corners, smooth rounded bottom corners
        path = QPainterPath()
        path.moveTo(0, 0)
        path.lineTo(w, 0)
        path.lineTo(w, h - r)
        path.quadTo(w, h, w - r, h)
        path.lineTo(r, h)
        path.quadTo(0, h, 0, h - r)
        path.closeSubpath()

        bg = QColor(*self._palette.notch_bg)
        bd = QColor(*self._palette.notch_border)
        p.fillPath(path, bg)
        p.setPen(QPen(bd, 1.0))
        p.drawPath(path)
