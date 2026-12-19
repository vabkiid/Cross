from __future__ import annotations

import os
import sys

# Cap OpenBLAS/OMP thread arenas BEFORE numpy imports (~400 MB less virtual commit!)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .config import PermissionLevel
from .controller import CrossController
from .screen import enable_per_monitor_dpi_v2
from .startup import trim_working_set
from .ui.notch import CrossNotchWindow
from .ui.overlay import GuideOverlay
from .ui.settings_window import CrossSettingsWindow


def _build_tray_icon() -> QIcon:
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#202020"))
    p.setPen(QPen(QColor("#60CDFF"), 2.0))
    p.drawRoundedRect(3, 3, 26, 26, 6, 6)
    p.drawLine(16, 7, 16, 12)
    p.drawLine(16, 20, 16, 25)
    p.drawLine(7, 16, 12, 16)
    p.drawLine(20, 16, 25, 16)
    p.end()
    return QIcon(pix)


def main() -> int:
    enable_per_monitor_dpi_v2()
    app = QApplication(sys.argv)
    app.setApplicationName("Cross")
    app.setQuitOnLastWindowClosed(False)

    ctrl = CrossController()
    overlay = GuideOverlay()

    settings_win: CrossSettingsWindow | None = None

    def open_settings() -> None:
        nonlocal settings_win
        if settings_win is None:
            settings_win = CrossSettingsWindow(ctrl, on_theme_changed=notch.apply_theme)
        settings_win.show()
        settings_win.raise_()
        settings_win.activateWindow()

    notch = CrossNotchWindow(
        on_open_settings=open_settings,
        on_permission_select=ctrl.set_permission_level,
        on_sleep_toggle=ctrl.toggle_sleep,
        on_confirm=ctrl.resolve_confirmation,
        on_copy_last=ctrl.copy_last_reply,
        on_set_alarm=ctrl.add_alarm_spec,
        on_dismiss_alarm=ctrl.dismiss_alarm,
        on_snooze_alarm=ctrl.snooze_alarm,
    )
    notch.set_permission_level(ctrl.permission_level)

    # Wire signals -> Overlay & Dynamic Notch
    ctrl.guide_norm.connect(overlay.show_reticle_norm)
    ctrl.guide_px.connect(overlay.show_reticle_px)
    ctrl.guide_clear.connect(overlay.clear_guides)

    ctrl.caption_changed.connect(notch.set_caption)
    ctrl.tpm_updated.connect(notch.set_tpm)
    ctrl.mic_level_changed.connect(notch.set_mic_level)
    ctrl.out_level_changed.connect(notch.set_out_level)
    ctrl.awake_changed.connect(notch.set_awake)
    ctrl.privacy_changed.connect(notch.set_privacy)
    ctrl.permission_changed.connect(lambda val: notch.set_permission_level(PermissionLevel(val)))
    ctrl.confirm_requested.connect(notch.show_confirm)
    ctrl.alarm_ringing.connect(notch.show_alarm_ringing)
    ctrl.alarm_cleared.connect(notch.clear_alarm_ringing)

    # System Tray Icon (clean zero-taskbar-clutter access)
    tray = QSystemTrayIcon(_build_tray_icon(), app)
    tray.setToolTip("Cross — Listening locally (0 TPM)")
    menu = QMenu()
    act_settings = menu.addAction("Open Settings")
    act_settings.triggered.connect(open_settings)
    act_notch = menu.addAction("Toggle Top Notch")
    act_notch.triggered.connect(lambda: notch.setVisible(not notch.isVisible()))
    menu.addSeparator()
    act_pm = menu.addAction("Permission: Ask Medium+")
    act_pm.triggered.connect(lambda: ctrl.set_permission_level(PermissionLevel.CONFIRM_MEDIUM))
    act_ph = menu.addAction("Permission: Ask High Only")
    act_ph.triggered.connect(lambda: ctrl.set_permission_level(PermissionLevel.CONFIRM_HIGH))
    act_pa = menu.addAction("Permission: Full Auto")
    act_pa.triggered.connect(lambda: ctrl.set_permission_level(PermissionLevel.FULL_AUTO))
    menu.addSeparator()
    act_quit = menu.addAction("Quit Cross")
    act_quit.triggered.connect(app.quit)
    tray.setContextMenu(menu)
    tray.activated.connect(
        lambda reason: open_settings() if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None
    )
    tray.show()

    app.aboutToQuit.connect(ctrl.stop_background)
    ctrl.start_background()
    notch.show()

    # Reclaim cold startup pages after initialization to sit cleanly in 70-180 MB RAM
    QTimer.singleShot(2500, trim_working_set)

    # Open Settings on first run if no API key is configured yet
    if not ctrl.has_api_key():
        open_settings()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
