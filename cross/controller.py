from __future__ import annotations

import asyncio
import threading
import time

from PySide6.QtCore import QObject, Signal

from .actions import (
    DesktopExecutor,
    KillSwitchMonitor,
    get_windows_clipboard,
    norm_to_px,
    set_windows_clipboard,
    should_confirm,
)
from .audio_engine import AudioEngine
from .config import CrossSettings, PermissionLevel, WakeMode, get_api_key, set_api_key
from .gemini_live import GeminiLiveBridge
from .grounding import (
    UiElement,
    draw_set_of_mark,
    format_elements_compact,
    inspect_foreground_uia,
    search_desktop_elements,
)
from .ocr import find_best_ocr_match, recognize_screen_ocr
from .privacy import check_privacy_block, get_foreground_window_info
from .scheduler import (
    AlarmEntry,
    AlarmStore,
    WatcherManager,
    evaluate_watcher_condition,
    make_alarm_ring_pcm_24k,
    parse_alarm_time,
)
from .screen import ScreenCapturer
from .tpm_budget import TpmBudgeter
from .vision_grounder import VisionGrounder


class CrossController(QObject):
    """Bridges the Qt Notch/Settings UI with the 0-TPM wake loop & Gemini Live worker thread."""

    status_changed = Signal(str)
    caption_changed = Signal(str)
    log_appended = Signal(str)
    tpm_updated = Signal(int, int, bool)
    mic_level_changed = Signal(float)
    out_level_changed = Signal(float)
    wake_heard = Signal(str)
    awake_changed = Signal(bool)
    connected_changed = Signal(bool)
    privacy_changed = Signal(str)
    permission_changed = Signal(str)
    confirm_requested = Signal(str, str)
    alarms_changed = Signal()
    alarm_ringing = Signal(str, str)   # time_label, label
    alarm_cleared = Signal()
    guide_norm = Signal(int, int, int, int, str, bool)
    guide_px = Signal(int, int, int, int, str, bool)
    guide_clear = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.settings = CrossSettings.load()
        self.permission_level = (
            PermissionLevel(self.settings.permission_level)
            if self.settings.permission_level in PermissionLevel._value2member_map_
            else PermissionLevel.FULL_AUTO
        )
        self.budget = TpmBudgeter(cap_tpm=self.settings.tpm_cap)
        self.capturer = ScreenCapturer()
        self._elements: list[UiElement] = []
        self._last_screen_bounds = (0, 0, 1920, 1080)
        self._force_frame = threading.Event()
        self._vision_grounder: VisionGrounder | None = None
        self._pending_pre_roll: list[bytes] = []
        self._pending_lock = threading.Lock()
        self._confirm_event: threading.Event | None = None
        self._confirm_approved = False
        self._bg_thread: threading.Thread | None = None
        self._sched_thread: threading.Thread | None = None
        self._bridge: GeminiLiveBridge | None = None
        self._running = threading.Event()
        self._connecting = threading.Event()
        self.alarms = AlarmStore()
        self.watchers = WatcherManager()
        self._alarm_chime_pcm = make_alarm_ring_pcm_24k()
        self._last_alarm_chime_ts = 0.0

        self.kill_switch = KillSwitchMonitor(
            on_abort=self._handle_abort,
            on_hotkey=self._handle_hotkey,
        )
        self.executor = DesktopExecutor(self.kill_switch)
        self.audio = AudioEngine(
            on_wake=self._handle_wake,
            on_mic_chunk=self._handle_mic_chunk,
            on_audio_end=self._handle_audio_end,
            on_mic_level=lambda lvl: self.mic_level_changed.emit(lvl),
            on_out_level=lambda lvl: self.out_level_changed.emit(lvl),
            on_wake_heard=lambda txt: self.wake_heard.emit(txt),
            on_status=self._emit_status,
        )
        self.audio.wake_mode = (
            WakeMode(self.settings.wake_mode)
            if self.settings.wake_mode in WakeMode._value2member_map_
            else WakeMode.CROSS_OR_HEY
        )
        self.audio.input_device_index = self.settings.input_device_index
        self.audio.follow_up_window_s = self.settings.follow_up_window_s
        self.audio.stay_awake = self.settings.stay_awake
        self.audio.chime_enabled = self.settings.chime_enabled
        self._last_reply_text: str = ""

    def _emit_status(self, msg: str) -> None:
        self.status_changed.emit(msg)
        self.caption_changed.emit(msg)

    def start_background(self) -> None:
        self.kill_switch.start()
        self.audio.start()
        self._running.set()
        self._bg_thread = threading.Thread(target=self._run_capture_and_tpm_loop, daemon=True)
        self._bg_thread.start()
        self._sched_thread = threading.Thread(target=self._run_scheduler_loop, daemon=True)
        self._sched_thread.start()
        self._emit_status('Listening locally for "Cross" · 0 TPM')

    def stop_background(self) -> None:
        self._running.clear()
        self.disconnect_session()
        self.audio.stop()
        self.kill_switch.stop()

    def set_permission_level(self, level: PermissionLevel) -> None:
        self.permission_level = level
        self.settings.permission_level = level.value
        self.settings.save()
        if self._bridge and self._bridge.is_connected:
            self._bridge.queue_permission_update(level.value)
        self.permission_changed.emit(level.value)
        label = {
            PermissionLevel.CONFIRM_MEDIUM: "Ask on Medium & High risk actions",
            PermissionLevel.CONFIRM_HIGH: "Ask on High risk actions only",
            PermissionLevel.FULL_AUTO: "Full Auto — no confirmation prompts",
        }[level]
        self.log_appended.emit(f"[PERM] {label}")
        self.caption_changed.emit(label)

    def set_wake_mode(self, wake_mode: WakeMode) -> None:
        self.audio.set_wake_mode(wake_mode)
        self.settings.wake_mode = wake_mode.value
        self.settings.save()
        note = " (Vosk unloaded — low RAM)" if wake_mode == WakeMode.PTT_ONLY else ""
        self.log_appended.emit(f"[WAKE] {wake_mode.value}{note}")

    def set_voice_name(self, voice_name: str) -> None:
        self.settings.voice_name = voice_name
        self.settings.save()
        self.log_appended.emit(f"[VOICE] Set to {voice_name} (applies on next connect)")
        if self.is_connected():
            self.disconnect_session()

    def set_chime_enabled(self, enabled: bool) -> None:
        self.audio.chime_enabled = enabled
        self.settings.chime_enabled = enabled
        self.settings.save()

    def set_user_name(self, name: str) -> None:
        clean = name.strip()[:40]
        self.settings.user_name = clean
        self.settings.save()
        if self._bridge and self._bridge.is_connected and clean:
            self._bridge.queue_context(f"[USER NAME: {clean}]")
        self.log_appended.emit(f"[NAME] Saved as '{clean}'" if clean else "[NAME] Cleared")

    def add_alarm_spec(self, time_spec: str, label: str = "Wake up") -> tuple[bool, str]:
        ts = parse_alarm_time(time_spec)
        if ts is None:
            return (False, f"Couldn't parse '{time_spec}'. Try '7:00 am' or 'in 20 minutes'.")
        entry = self.alarms.add_alarm(ts, label or "Wake up")
        self.alarms_changed.emit()
        msg = f"Alarm set for {entry.time_label()} ({entry.label})"
        self.log_appended.emit(f"[ALARM] {msg}")
        self.caption_changed.emit(msg)
        return (True, msg)

    def remove_alarm(self, id_or_label: str | None = None) -> bool:
        ok = self.alarms.remove_alarm(id_or_label)
        if ok:
            self.alarms_changed.emit()
            self.log_appended.emit("[ALARM] Removed")
        return ok

    def dismiss_alarm(self) -> None:
        self.alarms.dismiss_ringing()
        self.audio.clear_playback()
        self.alarm_cleared.emit()
        self.alarms_changed.emit()
        self.log_appended.emit("[ALARM] Dismissed")
        self.caption_changed.emit("Alarm dismissed")

    def snooze_alarm(self, minutes: int = 5) -> None:
        snoozed = self.alarms.snooze_ringing(minutes)
        self.audio.clear_playback()
        self.alarm_cleared.emit()
        self.alarms_changed.emit()
        if snoozed:
            msg = f"Snoozed until {snoozed.time_label()}"
            self.log_appended.emit(f"[ALARM] {msg}")
            self.caption_changed.emit(msg)

    def test_wake_alarm(self) -> None:
        entry = AlarmEntry(id="test", trigger_epoch=time.time(), label="Test wake-up", ringing=True)
        self._trigger_alarm_ring(entry)

    def _trigger_alarm_ring(self, entry: AlarmEntry) -> None:
        self._last_alarm_chime_ts = time.monotonic()
        self.audio.play_pcm(self._alarm_chime_pcm, sample_rate=24_000)
        self.audio.mark_reply_complete()
        self.alarm_ringing.emit(entry.time_label(), entry.label)
        self.alarms_changed.emit()
        self.log_appended.emit(f"[ALARM RINGING] {entry.time_label()} — {entry.label}")

        who = self.settings.user_name.strip() or "friend"
        wake_prompt = (
            f"[ALARM TRIGGERED NOW: {entry.time_label()}, label='{entry.label}'] "
            f"Wake {who} up right now! Call them by their name ({who}), speak warmly and energetically "
            f"like a real person gently waking them up, mention '{entry.label}' if relevant, and ask if they're awake."
        )
        # Ensure live voice session connects and speaks the wake-up call immediately
        self.send_text(wake_prompt)

    def set_stay_awake(self, enabled: bool) -> None:
        self.audio.stay_awake = enabled
        self.settings.stay_awake = enabled
        self.settings.save()
        msg = "Stay awake ON — stays listening until Sleep" if enabled else f"Auto-sleep after {int(self.settings.follow_up_window_s)} s silence"
        self.log_appended.emit(f"[AWAKE] {msg}")

    def copy_last_reply(self) -> bool:
        if not self._last_reply_text:
            return False
        ok = set_windows_clipboard(self._last_reply_text)
        if ok:
            self.caption_changed.emit("Copied last reply to clipboard")
            self.log_appended.emit(f"[CLIP] Copied {len(self._last_reply_text)} chars")
        return ok

    def set_input_device(self, device_index: int | None) -> None:
        self.settings.input_device_index = device_index
        self.settings.save()
        self.audio.set_input_device(device_index)
        self.log_appended.emit(f"[MIC] Switched input device to {device_index if device_index is not None else 'System Default'}")

    def set_api_key_value(self, key: str) -> bool:
        ok = set_api_key(key)
        self.log_appended.emit("[KEY] Saved to Windows Credential Manager" if ok else "[KEY] Failed to save key")
        return ok

    def has_api_key(self) -> bool:
        return bool(get_api_key())

    def is_connected(self) -> bool:
        return bool(self._bridge and self._bridge.is_connected)

    def toggle_sleep(self) -> None:
        if self.audio.is_awake():
            self.audio.set_awake(False)
            self.audio.clear_playback()
            self.awake_changed.emit(False)
            self._emit_status('Listening locally for "Cross" · 0 TPM')
        else:
            self.audio.play_wake_chime()
            self.audio.set_awake(True)
            self.awake_changed.emit(True)
            self._force_frame.set()
            if not self.is_connected():
                self.connect_session()
            else:
                self._emit_status("Listening…")

    def connect_session(self) -> None:
        key = get_api_key()
        if not key:
            self._emit_status("Add your free Gemini API key in Settings")
            return
        if self.is_connected() or self._connecting.is_set():
            return
        self._connecting.set()
        self._force_frame.set()
        threading.Thread(target=self._run_live_thread, args=(key,), daemon=True).start()

    def disconnect_session(self) -> None:
        bridge = self._bridge
        if bridge is not None:
            bridge.request_stop()
        self.audio.set_awake(False)
        self.audio.clear_playback()
        self.kill_switch.set_drive_active(False)
        self.awake_changed.emit(False)
        self.connected_changed.emit(False)
        self.guide_clear.emit()

    def send_text(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        self.log_appended.emit(f"YOU: {clean}")
        self.caption_changed.emit(clean)
        self.audio.set_awake(True)
        self.awake_changed.emit(True)
        if not self.is_connected():
            self.connect_session()

            def send_later():
                for _ in range(40):
                    time.sleep(0.15)
                    if self._bridge and self._bridge.is_connected:
                        self._force_frame.set()
                        self._bridge.queue_text(clean)
                        return

            threading.Thread(target=send_later, daemon=True).start()
        elif self._bridge:
            self._force_frame.set()
            self._bridge.queue_text(clean)

    def resolve_confirmation(self, approved: bool) -> None:
        self._confirm_approved = approved
        if self._confirm_event is not None:
            self._confirm_event.set()

    def _handle_abort(self, reason: str) -> None:
        if self.alarms.active_ringing() is not None:
            self.dismiss_alarm()
        canceled = self.watchers.remove()
        if canceled:
            self.log_appended.emit(f"[WATCH] Cancelled {canceled} active watcher(s)")
        self.audio.clear_playback()
        self.audio.set_awake(False)
        self.awake_changed.emit(False)
        self.kill_switch.set_drive_active(False)
        self.log_appended.emit(f"[ABORT] {reason}")
        self._emit_status(f"Paused — {reason}")

    def _handle_hotkey(self) -> None:
        self.toggle_sleep()

    def _handle_wake(self, phrase: str, pre_roll: list[bytes]) -> None:
        self.awake_changed.emit(True)
        self.log_appended.emit(f'[WAKE] "{phrase}" (flushing {len(pre_roll) * 100} ms pre-roll)')
        self.caption_changed.emit("Listening…")
        self._force_frame.set()
        if self.is_connected() and self._bridge:
            for chunk in pre_roll:
                self._bridge.queue_audio(chunk)
        else:
            with self._pending_lock:
                self._pending_pre_roll = list(pre_roll)
            self.connect_session()

    def _handle_mic_chunk(self, pcm_16k: bytes) -> None:
        bridge = self._bridge
        if bridge and bridge.is_connected:
            bridge.queue_audio(pcm_16k)

    def _handle_audio_end(self) -> None:
        bridge = self._bridge
        if bridge and bridge.is_connected:
            bridge.queue_audio_end()

    def _flush_pending_pre_roll(self, bridge: GeminiLiveBridge) -> None:
        with self._pending_lock:
            chunks = self._pending_pre_roll
            self._pending_pre_roll = []
        for chunk in chunks:
            bridge.queue_audio(chunk)

    def _run_live_thread(self, api_key: str) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        bridge = GeminiLiveBridge(
            api_key=api_key,
            settings=self.settings,
            budget=self.budget,
            on_audio_chunk=lambda pcm, rate: self.audio.play_pcm(pcm, sample_rate=rate),
            on_turn_complete=lambda: self.audio.mark_reply_complete(),
            on_text_out=self._handle_model_text,
            on_transcript_in=self._handle_user_transcript,
            on_tool_call=self._dispatch_tool_call,
            on_status=self._on_bridge_status,
            on_interrupt=lambda: self.audio.clear_playback(),
        )
        self._bridge = bridge
        self.kill_switch.set_drive_active(True)
        try:
            loop.run_until_complete(bridge.run())
        finally:
            self._connecting.clear()
            self._bridge = None
            self.connected_changed.emit(False)
            self.kill_switch.set_drive_active(False)
            loop.close()

    def _on_bridge_status(self, msg: str) -> None:
        self._emit_status(msg)
        if msg.startswith("Connected"):
            self._connecting.clear()
            self.connected_changed.emit(True)
            if self._bridge is not None:
                self._flush_pending_pre_roll(self._bridge)
        elif msg.startswith("Disconnected"):
            self._connecting.clear()

    def _handle_model_text(self, txt: str) -> None:
        clean = txt.strip()
        if clean:
            self._last_reply_text = clean
            self.log_appended.emit(f"CROSS: {clean}")
            self.caption_changed.emit(clean)

    def _handle_user_transcript(self, txt: str) -> None:
        clean = txt.strip()
        if clean:
            self.log_appended.emit(f"YOU: {clean}")
            self.caption_changed.emit(f"You: {clean}")

    def _get_vision_grounder(self) -> VisionGrounder:
        key = get_api_key()
        if self._vision_grounder is None or self._vision_grounder._api_key != key:
            self._vision_grounder = VisionGrounder(key)
        return self._vision_grounder

    def _locate_three_tier(self, target: str) -> tuple[tuple[int, int, int, int] | None, str, str]:
        """
        Thread-safe 3-tier finder (uses its own mss instance so GDI handles never clash):
        1. Deep Windows UIAutomation (depth 22, up to 450 controls across foreground + Taskbar)
        2. Full-resolution Windows 11 Native OCR (WinRT)
        3. Sub-pixel Gemini Flash box_2d visual grounding (separate free-tier quota!)
        Returns (box_px (x, y, w, h) | None, source_label, matched_name).
        """
        local_cap = ScreenCapturer()
        img, mon = local_cap.grab_full_pil()
        s_left, s_top, s_w, s_h = mon["left"], mon["top"], mon["width"], mon["height"]

        # Tier 1: Deep UIA (exact, 0 tokens, instant)
        el = search_desktop_elements(target, s_left, s_top, s_w, s_h)
        if el is not None:
            return el.box_px, "UIA", el.name

        # Tier 2: Full-res Windows 11 Native OCR (exact text box on canvases/PDFs/browsers)
        ocr_lines = recognize_screen_ocr(img, offset_left=s_left, offset_top=s_top)
        ocr_hit = find_best_ocr_match(target, ocr_lines, min_score=0.58)
        if ocr_hit is not None:
            return ocr_hit.box_px, "OCR", ocr_hit.text

        # Tier 3: Sub-pixel Gemini Flash box_2d vision grounding (icons, thumbnails, avatars)
        vis = self._get_vision_grounder().locate(
            img=img,
            target_description=target,
            screen_left=s_left,
            screen_top=s_top,
            screen_width=s_w,
            screen_height=s_h,
        )
        if vis is not None:
            return vis.box_px, f"VISION:{vis.model_used}", vis.label

        return None, "NONE", ""

    async def _dispatch_tool_call(self, call_id: str, name: str, args: dict) -> dict:
        self.log_appended.emit(f"[TOOL] {name} {args}")
        if name == "set_alarm":
            ok, msg = self.add_alarm_spec(str(args.get("time_spec", "")), str(args.get("label", "Wake up")))
            return {"ok": ok, "message": msg}

        if name == "list_alarms":
            items = [{"id": a.id, "time": a.time_label(), "label": a.label} for a in self.alarms.list_alarms()]
            return {"ok": True, "alarms": items}

        if name == "cancel_alarm":
            key = str(args.get("id_or_label") or "").strip() or None
            ok = self.remove_alarm(key)
            return {"ok": ok, "message": "Cancelled" if ok else "No matching alarm found"}

        if name == "watch_and_act":
            target = str(args.get("target_to_click", "")).strip()
            if not target:
                return {"ok": False, "error": "Empty target_to_click"}
            task = self.watchers.add(
                target_to_click=target,
                wait_appear=str(args.get("wait_appear") or ""),
                wait_disappear=str(args.get("wait_disappear") or ""),
                window_title=str(args.get("window_title") or ""),
                timeout_s=float(args.get("timeout_s") or 300),
            )
            self.log_appended.emit(
                f"[WATCH] Started id={task.id}: click '{task.target_to_click}' "
                f"(disappear='{task.wait_disappear}', appear='{task.wait_appear}')"
            )
            return {
                "ok": True,
                "watcher_id": task.id,
                "message": f"Watching in background for '{task.target_to_click}' (0 TPM until triggered).",
            }

        if name == "list_watchers":
            items = [
                {
                    "id": t.id,
                    "target": t.target_to_click,
                    "wait_appear": t.wait_appear,
                    "wait_disappear": t.wait_disappear,
                }
                for t in self.watchers.list_tasks()
            ]
            return {"ok": True, "watchers": items}

        if name == "cancel_watcher":
            wid = str(args.get("id") or "").strip() or None
            removed = self.watchers.remove(wid)
            return {"ok": True, "removed": removed}

        if name in ("find_and_click", "locate_on_screen"):
            target = str(args.get("target", "")).strip()
            if not target:
                return {"ok": False, "error": "Empty target"}
            win = get_foreground_window_info()
            blocked = check_privacy_block(win.title, win.process_name, self.settings.extra_privacy_terms)
            if blocked:
                return {"ok": False, "error": f"Privacy pause active: {blocked}"}

            self.caption_changed.emit(f"Finding: {target[:42]}…")
            box, source, matched = await asyncio.to_thread(self._locate_three_tier, target)
            if box is None:
                msg = f"Could not find '{target}' on screen."
                self.log_appended.emit(f"[FIND] MISS '{target}'")
                return {"ok": False, "error": msg}

            bx, by, bw, bh = box
            cx = bx + bw // 2
            cy = by + bh // 2
            label = f"{matched[:30]} [{source.split(':')[0]}]"

            if name == "locate_on_screen":
                self.guide_px.emit(bx, by, bw, bh, label, False)
                self.log_appended.emit(f"[FIND] {source} -> '{matched}' @({cx},{cy})")
                return {"ok": True, "found": matched, "source": source, "center_px": [cx, cy]}

            # Direct click on exact UIA / OCR / box_2d target
            self.executor.click_exact_px(
                cx,
                cy,
                button=str(args.get("button", "left")),
                double=bool(args.get("double", False)),
            )
            self.guide_px.emit(bx, by, bw, bh, label, False)
            self.log_appended.emit(f"[CLICK] {source} -> '{matched}' @({cx},{cy})")
            self._force_frame.set()
            return {"ok": True, "clicked": matched, "source": source, "center_px": [cx, cy]}

        if name == "wait_ms":
            ms = max(100, min(4000, int(args.get("ms", 900))))
            await asyncio.sleep(ms / 1000.0)
            self._force_frame.set()
            return {"ok": True, "waited_ms": ms}

        if name == "read_selected_text":
            def _read_sel() -> str:
                prev = get_windows_clipboard()
                # Clear briefly so we can detect whether anything was actually selected
                set_windows_clipboard("")
                self.executor.execute("press_keys", {"combo": "ctrl+c"}, PermissionLevel.FULL_AUTO, [], self._last_screen_bounds, bypass_confirm=True)
                time.sleep(0.14)
                selected = get_windows_clipboard() or ""
                if prev is not None:
                    set_windows_clipboard(prev)
                return selected

            text = await asyncio.to_thread(_read_sel)
            if not text.strip():
                return {"ok": False, "error": "No text selected (or app blocked Ctrl+C)."}
            self.log_appended.emit(f"[READ] {len(text)} chars from selection")
            return {"ok": True, "text": text[:4000]}

        if name == "scroll_and_find":
            target = str(args.get("target", "")).strip()
            direction = str(args.get("direction", "down")).lower()
            max_scrolls = max(1, min(6, int(args.get("max_scrolls", 4))))
            should_click = bool(args.get("click", True))
            if not target:
                return {"ok": False, "error": "Empty target"}
            win = get_foreground_window_info()
            blocked = check_privacy_block(win.title, win.process_name, self.settings.extra_privacy_terms)
            if blocked:
                return {"ok": False, "error": f"Privacy pause active: {blocked}"}

            def _scan_scroll() -> tuple[tuple[int, int, int, int] | None, str, str, int]:
                local_cap = ScreenCapturer()
                for step in range(max_scrolls + 1):
                    img, mon = local_cap.grab_full_pil()
                    sl, st, sw, sh = mon["left"], mon["top"], mon["width"], mon["height"]
                    el = search_desktop_elements(target, sl, st, sw, sh)
                    if el is not None:
                        return el.box_px, "UIA", el.name, step
                    ocr_lines = recognize_screen_ocr(img, offset_left=sl, offset_top=st)
                    hit = find_best_ocr_match(target, ocr_lines, min_score=0.60)
                    if hit is not None:
                        return hit.box_px, "OCR", hit.text, step
                    if step < max_scrolls:
                        self.executor.execute(
                            "scroll",
                            {"x": 500, "y": 500, "direction": direction, "amount": 5},
                            PermissionLevel.FULL_AUTO,
                            [],
                            (sl, st, sw, sh),
                            bypass_confirm=True,
                        )
                        time.sleep(0.45)
                return None, "NONE", "", max_scrolls

            self.caption_changed.emit(f"Searching: {target[:36]}…")
            box, src, matched, steps = await asyncio.to_thread(_scan_scroll)
            if box is None:
                return {"ok": False, "error": f"'{target}' not found after {max_scrolls} scrolls."}
            bx, by, bw, bh = box
            cx, cy = bx + bw // 2, by + bh // 2
            self.guide_px.emit(bx, by, bw, bh, f"{matched[:28]} [{src}]", False)
            if should_click:
                self.executor.click_exact_px(cx, cy)
                self._force_frame.set()
                self.log_appended.emit(f"[SCROLL+CLICK] {src}:{matched} after {steps} scrolls")
                return {"ok": True, "clicked": matched, "source": src, "scrolls": steps}
            self.log_appended.emit(f"[SCROLL+FIND] {src}:{matched} after {steps} scrolls")
            return {"ok": True, "found": matched, "source": src, "scrolls": steps}

        if name == "drag_and_drop":
            win = get_foreground_window_info()
            blocked = check_privacy_block(win.title, win.process_name, self.settings.extra_privacy_terms)
            if blocked:
                return {"ok": False, "error": f"Privacy pause active: {blocked}"}
            s_left, s_top, s_w, s_h = self._last_screen_bounds

            from_target = str(args.get("from_target") or "").strip()
            to_target = str(args.get("to_target") or "").strip()

            if from_target:
                f_box, f_src, f_lbl = await asyncio.to_thread(self._locate_three_tier, from_target)
                if f_box is None:
                    return {"ok": False, "error": f"Could not find drag source '{from_target}'."}
                sx, sy = f_box[0] + f_box[2] // 2, f_box[1] + f_box[3] // 2
            elif "from_x" in args and "from_y" in args:
                sx, sy = norm_to_px(args["from_x"], args["from_y"], s_left, s_top, s_w, s_h)
                f_box, f_src, f_lbl = (sx - 18, sy - 18, 36, 36), "XY", f"({sx},{sy})"
            else:
                return {"ok": False, "error": "Provide from_target or from_x/from_y."}

            if to_target:
                t_box, t_src, t_lbl = await asyncio.to_thread(self._locate_three_tier, to_target)
                if t_box is None:
                    return {"ok": False, "error": f"Could not find drag destination '{to_target}'."}
                ex, ey = t_box[0] + t_box[2] // 2, t_box[1] + t_box[3] // 2
            elif "to_x" in args and "to_y" in args:
                ex, ey = norm_to_px(args["to_x"], args["to_y"], s_left, s_top, s_w, s_h)
                t_box, t_src, t_lbl = (ex - 18, ey - 18, 36, 36), "XY", f"({ex},{ey})"
            else:
                return {"ok": False, "error": "Provide to_target or to_x/to_y."}

            await asyncio.to_thread(self.executor.drag_exact_px, sx, sy, ex, ey)
            self.guide_px.emit(t_box[0], t_box[1], t_box[2], t_box[3], f"Dragged → {t_lbl[:24]}", False)
            self.log_appended.emit(f"[DRAG] {f_src}:{f_lbl} → {t_src}:{t_lbl}")
            self._force_frame.set()
            return {"ok": True, "from": [sx, sy], "to": [ex, ey]}

        if name == "guide_highlight":
            x = int(args.get("x", 500))
            y = int(args.get("y", 500))
            w = int(args.get("w", 90))
            h = int(args.get("h", 48))
            label = str(args.get("label", "Look here"))
            self.guide_norm.emit(x, y, w, h, label, False)
            self.log_appended.emit(f"[GUIDE] {label} @({x},{y})")
            return {"ok": True, "shown": label}

        if name == "clear_guides":
            self.guide_clear.emit()
            return {"ok": True}

        if name == "look_again":
            self._force_frame.set()
            return {"ok": True, "note": "Fresh frame requested"}

        if name == "inspect_region":
            win = get_foreground_window_info()
            blocked = check_privacy_block(win.title, win.process_name, self.settings.extra_privacy_terms)
            if blocked:
                return {"ok": False, "error": f"Privacy pause active: {blocked}"}
            frame = self.capturer.capture_region_norm(
                int(args.get("x", 250)),
                int(args.get("y", 250)),
                int(args.get("w", 300)),
                int(args.get("h", 200)),
            )
            if self._bridge:
                self._bridge.queue_frame(frame.jpeg_bytes, frame.sent_width, frame.sent_height, "Zoomed region")
            return {"ok": True}

        if name == "request_confirmation":
            summary = str(args.get("action_summary", "Proceed with action?"))
            risk = str(args.get("risk", "high")).lower()
            if not should_confirm("high" if risk == "high" else "medium", self.permission_level):
                self.log_appended.emit(f"[AUTO-ALLOW] {summary}")
                return {"approved": True, "auto_approved": True}
            approved = self._await_user_confirmation(summary, risk)
            return {"approved": approved}

        result = self.executor.execute(
            tool_name=name,
            args=args,
            permission_level=self.permission_level,
            elements=self._elements,
            screen_bounds=self._last_screen_bounds,
        )
        if result.requires_confirm:
            approved = self._await_user_confirmation(result.message, result.risk_level)
            if not approved:
                return {"ok": False, "error": "User denied action"}
            result = self.executor.execute(
                tool_name=name,
                args=args,
                permission_level=self.permission_level,
                elements=self._elements,
                screen_bounds=self._last_screen_bounds,
                bypass_confirm=True,
            )

        if result.target_box is not None:
            bx, by, bw, bh = result.target_box
            self.guide_px.emit(bx, by, bw, bh, result.message[:36], False)

        self.log_appended.emit(f"[ACT] {result.message}")
        if result.ok:
            self._force_frame.set()
        return {"ok": result.ok, "message": result.message}

    def _await_user_confirmation(self, summary: str, risk: str) -> bool:
        self._confirm_approved = False
        self._confirm_event = threading.Event()
        self.confirm_requested.emit(summary, risk)
        self.log_appended.emit(f"[CONFIRM] {summary}")
        self._confirm_event.wait(timeout=30.0)
        self._confirm_event = None
        return self._confirm_approved

    def _run_capture_and_tpm_loop(self) -> None:
        last_tpm_emit = 0.0
        while self._running.is_set():
            time.sleep(0.35)
            now = time.monotonic()
            policy = self.budget.capture_policy(self.settings.jpeg_width, self.settings.jpeg_quality, now)
            if now - last_tpm_emit >= 0.8:
                last_tpm_emit = now
                self.tpm_updated.emit(self.budget.current_tpm(now), self.budget.cap_tpm, policy.throttled)

            # ZERO-TPM GUARANTEE: never capture or upload screen frames while Sleeping!
            if not self.audio.is_awake():
                continue

            bridge = self._bridge
            if bridge is None or not bridge.is_connected:
                continue

            win = get_foreground_window_info()
            mon = self.capturer.last_monitor
            elements, focused_pw = inspect_foreground_uia(
                screen_left=mon["left"],
                screen_top=mon["top"],
                screen_width=mon["width"],
                screen_height=mon["height"],
            )
            privacy_reason = check_privacy_block(
                win.title,
                win.process_name,
                self.settings.extra_privacy_terms,
                focused_is_password=focused_pw,
            )
            self.privacy_changed.emit(privacy_reason or "")
            if privacy_reason:
                continue

            force = self._force_frame.is_set()
            if not force and not policy.allow_auto_frames:
                continue

            frame = self.capturer.capture_if_changed(
                max_width=policy.jpeg_width,
                quality=policy.jpeg_quality,
                diff_threshold=policy.diff_threshold,
                min_interval_s=policy.min_interval_s,
                force=force,
                annotator=lambda im, m: draw_set_of_mark(
                    im,
                    elements,
                    m["left"],
                    m["top"],
                    m["width"],
                    m["height"],
                ),
            )
            if frame is not None:
                self._force_frame.clear()
                self._elements = elements
                self._last_screen_bounds = (
                    frame.screen_left,
                    frame.screen_top,
                    frame.screen_width,
                    frame.screen_height,
                )
                ui_ctx = format_elements_compact(elements, win.title, win.process_name)
                bridge.queue_frame(frame.jpeg_bytes, frame.sent_width, frame.sent_height, ui_ctx)

    def _run_scheduler_loop(self) -> None:
        """0-TPM local loop ticking alarms + conditional UI watchers every 2.0 s."""
        while self._running.is_set():
            time.sleep(2.0)
            # 1. Check due alarms
            for due in self.alarms.pop_due_alarms():
                self._trigger_alarm_ring(due)

            # Re-ring gentle chime every 18 s while an alarm stays un-dismissed
            ringing = self.alarms.active_ringing()
            if ringing is not None and (time.monotonic() - self._last_alarm_chime_ts) >= 18.0:
                self._last_alarm_chime_ts = time.monotonic()
                self.audio.play_pcm(self._alarm_chime_pcm, sample_rate=24_000)
                self.audio.mark_reply_complete()

            # 2. Check expired watchers
            for exp in self.watchers.prune_expired():
                self.log_appended.emit(f"[WATCH] Timed out: '{exp.target_to_click}'")
                self.caption_changed.emit(f"Watcher timed out: {exp.target_to_click[:26]}")

            # 3. Evaluate active conditional watchers locally (0 Gemini TPM!)
            tasks = self.watchers.list_tasks()
            if not tasks:
                continue

            win = get_foreground_window_info()
            blocked = check_privacy_block(win.title, win.process_name, self.settings.extra_privacy_terms)
            if blocked:
                continue

            local_cap = ScreenCapturer()
            try:
                img, mon = local_cap.grab_full_pil()
            except Exception:
                continue
            sl, st, sw, sh = mon["left"], mon["top"], mon["width"], mon["height"]
            ocr_lines = recognize_screen_ocr(img, offset_left=sl, offset_top=st)
            ocr_texts = [ln.text.lower() for ln in ocr_lines]

            for task in tasks:
                if task.window_title and task.window_title.lower() not in win.title.lower():
                    continue
                uia_hit = search_desktop_elements(task.target_to_click, sl, st, sw, sh)
                ocr_hit = find_best_ocr_match(task.target_to_click, ocr_lines, min_score=0.60) if uia_hit is None else None
                target_present = (uia_hit is not None) or (ocr_hit is not None)
                target_box = uia_hit.box_px if uia_hit is not None else (ocr_hit.box_px if ocr_hit is not None else None)
                fire, saw_dis = evaluate_watcher_condition(task, ocr_texts, target_present, target_present)
                if saw_dis != task.saw_disappear_text:
                    self.watchers.update_saw_disappear(task.id, saw_dis)
                if fire and target_box is not None:
                    self.watchers.remove(task.id)
                    bx, by, bw, bh = target_box
                    cx, cy = bx + bw // 2, by + bh // 2
                    self.executor.click_exact_px(cx, cy)
                    self.guide_px.emit(bx, by, bw, bh, f"Auto: {task.target_to_click[:22]}", False)
                    self.audio.play_wake_chime()
                    done_msg = f"Done — clicked '{task.target_to_click}'"
                    self.log_appended.emit(f"[WATCH DONE] {done_msg}")
                    self.caption_changed.emit(done_msg)
                    if self._bridge and self._bridge.is_connected:
                        who = self.settings.user_name.strip()
                        prefix = f"{who}, " if who else ""
                        self._bridge.queue_text(
                            f"[BACKGROUND TASK COMPLETE] Inform the user briefly in 1 short sentence: {prefix}the condition finished and I clicked '{task.target_to_click}'."
                        )
