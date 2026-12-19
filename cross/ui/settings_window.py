from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..audio_engine import list_input_devices
from ..config import AVAILABLE_VOICES, PermissionLevel, WakeMode
from ..controller import CrossController
from ..startup import get_process_memory_mb, is_startup_enabled, set_startup_enabled, trim_working_set
from ..win11_style import apply_win11_backdrop, resolve_is_dark
from .theme import build_fluent_stylesheet, get_fluent_palette


def _make_card(title: str, description: str, trailing: QWidget | None = None) -> QFrame:
    card = QFrame()
    card.setObjectName("settingsCard")
    lay = QHBoxLayout(card)
    lay.setContentsMargins(16, 12, 16, 12)
    lay.setSpacing(12)

    txt = QVBoxLayout()
    txt.setSpacing(2)
    t = QLabel(title)
    t.setObjectName("cardTitle")
    d = QLabel(description)
    d.setObjectName("cardDesc")
    d.setWordWrap(True)
    txt.addWidget(t)
    txt.addWidget(d)
    lay.addLayout(txt, 1)

    if trailing is not None:
        lay.addWidget(trailing)
    return card


class CrossSettingsWindow(QWidget):
    """Native Windows 11 Settings-style window (opened only from the Notch gear or System Tray)."""

    def __init__(self, controller: CrossController, on_theme_changed) -> None:
        super().__init__()
        self.ctrl = controller
        self._on_theme_changed = on_theme_changed
        self.setWindowTitle("Cross — Settings")
        self.resize(560, 680)
        self._build_ui()
        self.apply_theme(controller.settings.theme)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        try:
            apply_win11_backdrop(int(self.winId()), dark=resolve_is_dark(self.ctrl.settings.theme), acrylic=False)
        except Exception:
            pass

    def closeEvent(self, event) -> None:  # noqa: N802
        # Hide instead of quitting so the top-center Notch keeps running!
        event.ignore()
        self.hide()

    def apply_theme(self, theme_pref: str) -> None:
        p = get_fluent_palette(theme_pref)
        self.setStyleSheet(build_fluent_stylesheet(p))
        try:
            apply_win11_backdrop(int(self.winId()), dark=p.is_dark, acrylic=False)
        except Exception:
            pass

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("scrollContent")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(24, 20, 24, 24)
        lay.setSpacing(10)

        title = QLabel("Cross")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        sub = QLabel("Always-on voice & screen assistant · 0 TPM while sleeping")
        sub.setObjectName("cardDesc")
        lay.addWidget(sub)
        lay.addSpacing(8)

        # --- PROFILE & WAKE-UP ALARM ---
        sec_prof = QLabel("Personalization & Wake-Up Alarm")
        sec_prof.setObjectName("sectionTitle")
        lay.addWidget(sec_prof)

        name_box = QWidget()
        name_box.setStyleSheet("background: transparent;")
        nl = QHBoxLayout(name_box)
        nl.setContentsMargins(0, 0, 0, 0)
        self.name_input = QLineEdit(self.ctrl.settings.user_name)
        self.name_input.setPlaceholderText("Your name…")
        self.name_input.returnPressed.connect(lambda: self.ctrl.set_user_name(self.name_input.text()))
        save_name_btn = QPushButton("Save")
        save_name_btn.clicked.connect(lambda: self.ctrl.set_user_name(self.name_input.text()))
        nl.addWidget(self.name_input)
        nl.addWidget(save_name_btn)
        lay.addWidget(_make_card("Your name", "Cross calls you by this name when speaking and waking you up.", name_box))

        alarm_card = QFrame()
        alarm_card.setObjectName("settingsCard")
        al = QVBoxLayout(alarm_card)
        al.setContentsMargins(16, 12, 16, 12)
        al.setSpacing(6)
        at = QLabel("Upcoming Wake-Up Alarms")
        at.setObjectName("cardTitle")
        al.addWidget(at)
        self.alarms_lbl = QLabel("")
        self.alarms_lbl.setObjectName("mono")
        self.alarms_lbl.setWordWrap(True)
        al.addWidget(self.alarms_lbl)
        ab = QHBoxLayout()
        test_alarm_btn = QPushButton("Test wake-up call")
        test_alarm_btn.setProperty("accent", True)
        test_alarm_btn.clicked.connect(self.ctrl.test_wake_alarm)
        clear_alarms_btn = QPushButton("Clear all")
        clear_alarms_btn.clicked.connect(lambda: self.ctrl.remove_alarm(None))
        ab.addWidget(test_alarm_btn)
        ab.addWidget(clear_alarms_btn)
        ab.addStretch(1)
        al.addLayout(ab)
        lay.addWidget(alarm_card)
        self._refresh_alarms()
        self.ctrl.alarms_changed.connect(self._refresh_alarms)

        # --- VOICE ---
        lay.addSpacing(6)
        sec_voice = QLabel("Voice & Playback")
        sec_voice.setObjectName("sectionTitle")
        lay.addWidget(sec_voice)

        self.voice_combo = QComboBox()
        for v in AVAILABLE_VOICES:
            self.voice_combo.addItem(v, v)
        vi = self.voice_combo.findData(self.ctrl.settings.voice_name)
        if vi >= 0:
            self.voice_combo.setCurrentIndex(vi)
        self.voice_combo.currentIndexChanged.connect(
            lambda: self.ctrl.set_voice_name(str(self.voice_combo.currentData()))
        )
        lay.addWidget(_make_card("Assistant voice", "Aoede and Charon speak calmly and naturally.", self.voice_combo))

        chime_box = QWidget()
        chime_box.setStyleSheet("background: transparent;")
        cl = QHBoxLayout(chime_box)
        cl.setContentsMargins(0, 0, 0, 0)
        self.chime_chk = QCheckBox("Enabled")
        self.chime_chk.setChecked(self.ctrl.settings.chime_enabled)
        self.chime_chk.toggled.connect(self.ctrl.set_chime_enabled)
        test_chime = QPushButton("Test chime")
        test_chime.clicked.connect(lambda: self.ctrl.audio.play_wake_chime())
        cl.addWidget(self.chime_chk)
        cl.addWidget(test_chime)
        lay.addWidget(_make_card("Wake chime", "Plays a soft local tone the instant 'Cross' triggers.", chime_box))

        # --- MICROPHONE & WAKE WORD ---
        lay.addSpacing(6)
        sec_mic = QLabel("Microphone & Wake Word (0 TPM Local)")
        sec_mic.setObjectName("sectionTitle")
        lay.addWidget(sec_mic)

        self.mic_combo = QComboBox()
        self.mic_combo.addItem("System Default", None)
        for idx, name in list_input_devices():
            self.mic_combo.addItem(name[:34], idx)
        mi = self.mic_combo.findData(self.ctrl.settings.input_device_index)
        if mi >= 0:
            self.mic_combo.setCurrentIndex(mi)
        self.mic_combo.currentIndexChanged.connect(
            lambda: self.ctrl.set_input_device(self.mic_combo.currentData())
        )
        lay.addWidget(_make_card("Input microphone", "Pick your real headset/mic if wake word doesn't react.", self.mic_combo))

        self.wake_combo = QComboBox()
        self.wake_combo.addItem("Fast — 'Cross' / 'Hey Cross'", WakeMode.CROSS_OR_HEY.value)
        self.wake_combo.addItem("Balanced — 'Hey Cross' only", WakeMode.HEY_CROSS_ONLY.value)
        self.wake_combo.addItem("Manual — Ctrl+Alt+Space only", WakeMode.PTT_ONLY.value)
        wi = self.wake_combo.findData(self.ctrl.settings.wake_mode)
        if wi >= 0:
            self.wake_combo.setCurrentIndex(wi)
        self.wake_combo.currentIndexChanged.connect(
            lambda: self.ctrl.set_wake_mode(WakeMode(str(self.wake_combo.currentData())))
        )
        lay.addWidget(_make_card("Wake sensitivity", "Uses confusable decoy words + confidence gating to stop random triggers.", self.wake_combo))

        # Live Mic & Wake-Word Tester card
        tester_card = QFrame()
        tester_card.setObjectName("settingsCard")
        tl = QVBoxLayout(tester_card)
        tl.setContentsMargins(16, 12, 16, 12)
        tl.setSpacing(6)
        tt = QLabel("Live Mic & Wake Tester")
        tt.setObjectName("cardTitle")
        tl.addWidget(tt)
        self.mic_bar = QProgressBar()
        self.mic_bar.setRange(0, 100)
        self.mic_bar.setTextVisible(False)
        tl.addWidget(self.mic_bar)
        self.heard_lbl = QLabel('Say "Cross" now — local heard words appear here…')
        self.heard_lbl.setObjectName("mono")
        tl.addWidget(self.heard_lbl)
        lay.addWidget(tester_card)

        self.stay_awake_chk = QCheckBox("Keep listening")
        self.stay_awake_chk.setChecked(self.ctrl.settings.stay_awake)
        self.stay_awake_chk.toggled.connect(self.ctrl.set_stay_awake)
        lay.addWidget(
            _make_card(
                "Stay awake until Sleep",
                "Once opened or woken, Cross stays active until you click Sleep (silence still uses 0 audio tokens).",
                self.stay_awake_chk,
            )
        )

        self.startup_chk = QCheckBox("Start at login")
        self.startup_chk.setChecked(is_startup_enabled())
        self.startup_chk.toggled.connect(self._toggle_startup)
        lay.addWidget(
            _make_card(
                "Launch on Windows startup",
                "Starts silently into the top-center Notch via HKCU Run (no admin required).",
                self.startup_chk,
            )
        )

        mem_box = QWidget()
        mem_box.setStyleSheet("background: transparent;")
        ml = QHBoxLayout(mem_box)
        ml.setContentsMargins(0, 0, 0, 0)
        self.ram_lbl = QLabel("RAM — MB")
        self.ram_lbl.setObjectName("mono")
        trim_btn = QPushButton("Trim RAM")
        trim_btn.clicked.connect(self._trim_ram)
        ml.addWidget(self.ram_lbl)
        ml.addWidget(trim_btn)
        lay.addWidget(
            _make_card(
                "Memory footprint",
                "Vosk (~125 MB) auto-unloads in Manual wake mode. Target: 70–185 MB.",
                mem_box,
            )
        )

        self._ram_timer = QTimer(self)
        self._ram_timer.setInterval(2000)
        self._ram_timer.timeout.connect(self._refresh_ram)
        self._ram_timer.start()
        self._refresh_ram()

        # --- APPEARANCE & MODE ---
        lay.addSpacing(6)
        sec_ui = QLabel("Appearance & Behavior")
        sec_ui.setObjectName("sectionTitle")
        lay.addWidget(sec_ui)

        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Sync with Windows", "system")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("Dark", "dark")
        ti = self.theme_combo.findData(self.ctrl.settings.theme)
        if ti >= 0:
            self.theme_combo.setCurrentIndex(ti)
        self.theme_combo.currentIndexChanged.connect(self._theme_changed)
        lay.addWidget(_make_card("Theme", "Follows Windows 11 Light/Dark mode and system accent color.", self.theme_combo))

        self.perm_combo = QComboBox()
        self.perm_combo.addItem("Ask on Medium & High risk", PermissionLevel.CONFIRM_MEDIUM.value)
        self.perm_combo.addItem("Ask on High risk only", PermissionLevel.CONFIRM_HIGH.value)
        self.perm_combo.addItem("Full Auto — No prompts", PermissionLevel.FULL_AUTO.value)
        pi = self.perm_combo.findData(self.ctrl.permission_level.value)
        if pi >= 0:
            self.perm_combo.setCurrentIndex(pi)
        self.perm_combo.currentIndexChanged.connect(
            lambda: self.ctrl.set_permission_level(PermissionLevel(str(self.perm_combo.currentData())))
        )
        lay.addWidget(
            _make_card(
                "Permission level",
                "Choose how risky actions can run without asking. Full Auto executes anything you ask directly (double-Esc still aborts anytime).",
                self.perm_combo,
            )
        )

        # --- API KEY ---
        lay.addSpacing(6)
        sec_api = QLabel("Gemini Free API Key")
        sec_api.setObjectName("sectionTitle")
        lay.addWidget(sec_api)

        key_card = QFrame()
        key_card.setObjectName("settingsCard")
        kl = QVBoxLayout(key_card)
        kl.setContentsMargins(16, 12, 16, 12)
        kl.setSpacing(8)
        kt = QLabel("Google AI Studio key (Windows Credential Manager)")
        kt.setObjectName("cardTitle")
        kl.addWidget(kt)
        kr = QHBoxLayout()
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText(
            "Saved in Credential Manager" if self.ctrl.has_api_key() else "Paste free Gemini API key…"
        )
        save_btn = QPushButton("Save key")
        save_btn.setProperty("accent", True)
        save_btn.clicked.connect(self._save_key)
        kr.addWidget(self.key_input, 1)
        kr.addWidget(save_btn)
        kl.addLayout(kr)
        lay.addWidget(key_card)

        # --- QUICK CHAT & LOG ---
        lay.addSpacing(6)
        log_hdr = QHBoxLayout()
        sec_log = QLabel("Activity Log & Manual Prompt")
        sec_log.setObjectName("sectionTitle")
        copy_log_btn = QPushButton("Copy last reply")
        copy_log_btn.clicked.connect(lambda: self.ctrl.copy_last_reply())
        log_hdr.addWidget(sec_log)
        log_hdr.addStretch(1)
        log_hdr.addWidget(copy_log_btn)
        lay.addLayout(log_hdr)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(130)
        self.log_box.setMaximumBlockCount(180)
        lay.addWidget(self.log_box)

        cr = QHBoxLayout()
        self.cmd_input = QLineEdit()
        self.cmd_input.setPlaceholderText("Type a prompt for Cross (optional)…")
        self.cmd_input.returnPressed.connect(self._send_cmd)
        send_btn = QPushButton("Send")
        send_btn.setProperty("accent", True)
        send_btn.clicked.connect(self._send_cmd)
        cr.addWidget(self.cmd_input, 1)
        cr.addWidget(send_btn)
        lay.addLayout(cr)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        # Connect controller diagnostic signals
        self.ctrl.mic_level_changed.connect(lambda lvl: self.mic_bar.setValue(int(lvl * 100)))
        self.ctrl.wake_heard.connect(lambda txt: self.heard_lbl.setText(f'Heard locally: "{txt}"'))
        self.ctrl.log_appended.connect(self.log_box.appendPlainText)
        self.ctrl.permission_changed.connect(self._sync_perm_combo)

    def _theme_changed(self) -> None:
        val = str(self.theme_combo.currentData())
        self.ctrl.settings.theme = val
        self.ctrl.settings.save()
        self.apply_theme(val)
        self._on_theme_changed(val)

    def _sync_perm_combo(self, perm_val: str) -> None:
        idx = self.perm_combo.findData(perm_val)
        if idx >= 0 and self.perm_combo.currentIndex() != idx:
            self.perm_combo.blockSignals(True)
            self.perm_combo.setCurrentIndex(idx)
            self.perm_combo.blockSignals(False)

    def _save_key(self) -> None:
        raw = self.key_input.text().strip()
        if not raw:
            return
        if self.ctrl.set_api_key_value(raw):
            self.key_input.clear()
            self.key_input.setPlaceholderText("Saved in Credential Manager")

    def _refresh_alarms(self) -> None:
        items = self.ctrl.alarms.list_alarms()
        if not items:
            self.alarms_lbl.setText("No alarms set. Use the Notch 'Alarm' button or say \"Cross, set an alarm for 7 am\".")
        else:
            lines = [f"• {a.time_label()} — {a.label}" + (" (RINGING)" if a.ringing else "") for a in items]
            self.alarms_lbl.setText("\n".join(lines))

    def _toggle_startup(self, checked: bool) -> None:
        ok = set_startup_enabled(checked)
        if not ok:
            self.startup_chk.blockSignals(True)
            self.startup_chk.setChecked(is_startup_enabled())
            self.startup_chk.blockSignals(False)
        else:
            self.ctrl.log_appended.emit(f"[STARTUP] {'Enabled' if checked else 'Disabled'} launch on login")

    def _refresh_ram(self) -> None:
        ws_mb, _ = get_process_memory_mb()
        self.ram_lbl.setText(f"{ws_mb:.0f} MB")

    def _trim_ram(self) -> None:
        trim_working_set()
        self._refresh_ram()

    def _send_cmd(self) -> None:
        txt = self.cmd_input.text().strip()
        if not txt:
            return
        self.cmd_input.clear()
        self.ctrl.send_text(txt)
