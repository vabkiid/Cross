from __future__ import annotations

import numpy as np
from PySide6.QtCore import QRect

from cross.actions import (
    DesktopExecutor,
    KillSwitchMonitor,
    classify_risk,
    compute_drag_points,
    compute_snap_rect,
    get_windows_clipboard,
    norm_to_px,
    set_windows_clipboard,
    should_confirm,
)
from cross.audio_engine import (
    PcmPlaybackBuffer,
    make_chime_pcm_24k,
    matches_wake_phrase,
    matches_wake_words,
    parse_pcm_rate,
    resample_int16_mono,
)
from cross.config import PermissionLevel, WakeMode
from cross.grounding import UiElement, draw_set_of_mark, find_best_uia_match, format_elements_compact
from cross.ocr import OcrLine, find_best_ocr_match, recognize_screen_ocr, score_text_match
from cross.privacy import check_privacy_block
from cross.screen import ScreenCapturer
from cross.tpm_budget import TpmBudgeter
from cross.ui.notch import compute_notch_geometry
from cross.vision_grounder import parse_box_2d_json
from cross.win11_style import resolve_is_dark


def test_tpm_budget_prunes_and_throttles():
    b = TpmBudgeter(cap_tpm=65_000, window_s=60.0)
    b.record(20_000, now=100.0)
    assert b.current_tpm(now=100.0) == 20_000
    assert not b.capture_policy(now=100.0).throttled

    b.record(25_000, now=110.0)
    pol_mid = b.capture_policy(now=110.0)
    assert pol_mid.throttled
    assert pol_mid.allow_auto_frames
    assert pol_mid.jpeg_width <= 768

    b.record(15_000, now=120.0)
    pol_high = b.capture_policy(now=120.0)
    assert pol_high.throttled
    assert not pol_high.allow_auto_frames
    assert pol_high.jpeg_width <= 640

    assert b.current_tpm(now=185.0) == 0
    assert not b.capture_policy(now=185.0).throttled


def test_tpm_audio_and_image_estimates():
    b = TpmBudgeter()
    assert b.record_audio_pcm(32_000) == 32
    assert b.record_image(1024, 576) == 516


def test_pcm_playback_buffer_preserves_exact_order_and_prebuffers():
    buf = PcmPlaybackBuffer(sample_rate=24_000, prebuffer_ms=100)  # 4800 bytes prebuffer
    # Write uneven chunks with sequential int16 samples 0..2999 (6000 bytes)
    samples = np.arange(3000, dtype=np.int16)
    raw = samples.tobytes()

    # First chunk smaller than prebuffer -> outputs silence while priming!
    buf.write(raw[:2000])
    out_prime = buf.read(1000)
    assert np.all(np.frombuffer(out_prime, dtype=np.int16) == 0)

    # Feed uneven chunks across boundaries — v0.1 FIFO leftover bug would scramble these!
    buf.write(raw[2000:3332])
    buf.write(raw[3332:5000])
    buf.write(raw[5000:])

    # Now primed! Read in uneven 1300-byte slices and verify ZERO out-of-order samples
    collected = bytearray()
    for _ in range(4):
        collected.extend(buf.read(1300))
    got = np.frombuffer(bytes(collected), dtype=np.int16)
    assert np.array_equal(got, samples[: got.size])

    # Short utterance with mark_turn_end() flushes immediately without waiting for prebuffer
    buf.clear()
    short = np.arange(100, 140, dtype=np.int16).tobytes()
    buf.write(short)
    buf.mark_turn_end()
    out_short = buf.read(200)
    assert np.frombuffer(out_short, dtype=np.int16)[0] == 100


def test_parse_pcm_rate_resample_and_chime():
    assert parse_pcm_rate("audio/pcm;rate=24000") == 24000
    assert parse_pcm_rate("audio/pcm; rate=16000") == 16000
    assert parse_pcm_rate(None) == 24000
    src = np.linspace(0, 10000, 160, dtype=np.int16).tobytes()
    dst = resample_int16_mono(src, 16000, 24000)
    assert len(dst) == 480  # 240 int16 samples * 2 bytes
    chime = make_chime_pcm_24k()
    assert len(chime) > 2000 and len(chime) % 2 == 0


def test_privacy_block_detects_sensitive_apps_and_fields():
    assert check_privacy_block("Vault", "Bitwarden.exe") is not None
    assert check_privacy_block("Database.kdbx", "KeePassXC.exe") is not None
    assert check_privacy_block("Enter OTP verification", "chrome.exe") is not None
    assert check_privacy_block("HDFC NetBanking", "msedge.exe") is not None
    assert check_privacy_block("Notepad", "notepad.exe", focused_is_password=True) is not None
    assert check_privacy_block("Client Secret", "notepad.exe", extra_terms=["client secret"]) is not None
    assert check_privacy_block("Fieldlink - YouTube", "chrome.exe") is None


def test_change_gate_mean_diff():
    a = np.zeros((36, 64), dtype=np.float32)
    b = np.zeros((36, 64), dtype=np.float32)
    c = np.ones((36, 64), dtype=np.float32) * 0.2
    assert ScreenCapturer.mean_diff(None, a) == 1.0
    assert ScreenCapturer.mean_diff(a, b) == 0.0
    assert abs(ScreenCapturer.mean_diff(a, c) - 0.2) < 1e-4


def test_compact_ui_element_formatting():
    els = [UiElement(1, "ButtonControl", 'Search "Web"', 100, 50, 200, 90, 78, 65)]
    txt = format_elements_compact(els, "Chrome", "chrome.exe")
    assert '[1] Button "Search \'Web\'" @(78,65)' in txt


def test_risk_classifier_and_coordinate_mapping():
    assert classify_risk("request_confirmation", {"action_summary": "Delete folder", "risk": "high"}) == ("high", "Delete folder")
    assert classify_risk("request_confirmation", {"action_summary": "Close tab", "risk": "medium"}) == ("medium", "Close tab")
    assert classify_risk("type_text", {"text": "rm -rf /important"})[0] == "high"
    assert classify_risk("press_keys", {"combo": "alt+f4"})[0] == "medium"
    assert classify_risk("press_keys", {"combo": "shift+delete"})[0] == "high"
    assert classify_risk("open_url", {"url": "file:///C:/Windows/System32"})[0] == "high"
    assert classify_risk("open_url", {"url": "https://example.com"}) is None
    assert classify_risk("click_element", {"id": 3}) is None
    assert norm_to_px(500, 500, 1920, 0, 1920, 1080) == (2880, 540)
    assert norm_to_px(-10, 1500, 0, 0, 1920, 1080) == (0, 1080)


def test_executor_enforces_permission_tiers():
    ks = KillSwitchMonitor(on_abort=lambda _: None, on_hotkey=lambda: None)
    ex = DesktopExecutor(ks)
    els = [UiElement(4, "ButtonControl", "Apply", 200, 300, 300, 340, 130, 296)]

    # should_confirm matrix
    assert should_confirm("medium", PermissionLevel.CONFIRM_MEDIUM) is True
    assert should_confirm("high", PermissionLevel.CONFIRM_MEDIUM) is True
    assert should_confirm("medium", PermissionLevel.CONFIRM_HIGH) is False
    assert should_confirm("high", PermissionLevel.CONFIRM_HIGH) is True
    assert should_confirm("medium", PermissionLevel.FULL_AUTO) is False
    assert should_confirm("high", PermissionLevel.FULL_AUTO) is False

    # Alt+F4 prompts on CONFIRM_MEDIUM, not on CONFIRM_HIGH or FULL_AUTO
    r_med = ex.execute("press_keys", {"combo": "alt+f4"}, PermissionLevel.CONFIRM_MEDIUM, els)
    assert not r_med.ok and r_med.requires_confirm and r_med.risk_level == "medium"

    # Destructive text prompts on CONFIRM_HIGH, allowed without prompt in FULL_AUTO (bypass test via classify)
    r_high = ex.execute("type_text", {"text": "rm -rf /tmp/test"}, PermissionLevel.CONFIRM_HIGH, els)
    assert not r_high.ok and r_high.requires_confirm and r_high.risk_level == "high"

    # Non-HTTP URL scheme stays hard-blocked even in FULL_AUTO
    r_url = ex.execute("open_url", {"url": "file:///C:/Windows/System32"}, PermissionLevel.FULL_AUTO, els)
    assert not r_url.ok and not r_url.requires_confirm

    # Missing element ID returns clean failure
    r_missing = ex.execute("click_element", {"id": 99}, PermissionLevel.FULL_AUTO, els)
    assert not r_missing.ok


def test_wake_word_strict_confidence_and_decoys():
    # Exact string checks reject phonetic junk and unrelated words
    assert matches_wake_phrase("cross", WakeMode.CROSS_OR_HEY)
    assert matches_wake_phrase("hey cross", WakeMode.CROSS_OR_HEY)
    assert matches_wake_phrase("hey cross", WakeMode.HEY_CROSS_ONLY)
    assert not matches_wake_phrase("cross", WakeMode.HEY_CROSS_ONLY)
    assert not matches_wake_phrase("kross", WakeMode.CROSS_OR_HEY)
    assert not matches_wake_phrase("cras", WakeMode.CROSS_OR_HEY)
    assert not matches_wake_phrase("hey across", WakeMode.CROSS_OR_HEY)
    assert not matches_wake_phrase("across", WakeMode.CROSS_OR_HEY)
    assert not matches_wake_phrase("crosswalk", WakeMode.CROSS_OR_HEY)
    assert not matches_wake_phrase("[unk]", WakeMode.CROSS_OR_HEY)
    assert not matches_wake_phrase("cross", WakeMode.PTT_ONLY)

    # Confidence-gated Vosk word array checks
    ok, c = matches_wake_words([{"word": "cross", "conf": 0.94}], WakeMode.CROSS_OR_HEY)
    assert ok and c == 0.94
    ok, c = matches_wake_words([{"word": "cross", "conf": 0.58}], WakeMode.CROSS_OR_HEY)
    assert not ok and c == 0.58  # low confidence rejected!
    ok, _ = matches_wake_words([{"word": "class", "conf": 0.99}], WakeMode.CROSS_OR_HEY)
    assert not ok
    ok, _ = matches_wake_words([{"word": "hey", "conf": 0.85}, {"word": "cross", "conf": 0.91}], WakeMode.HEY_CROSS_ONLY)
    assert ok
    ok, _ = matches_wake_words([{"word": "hey", "conf": 0.40}, {"word": "cross", "conf": 0.95}], WakeMode.HEY_CROSS_ONLY)
    assert not ok  # weak prefix rejected in HEY_CROSS_ONLY
    ok, _ = matches_wake_words([{"word": "hey", "conf": 0.95}, {"word": "guys", "conf": 0.95}], WakeMode.CROSS_OR_HEY)
    assert not ok
    ok, _ = matches_wake_words(
        [{"word": "the", "conf": 0.9}, {"word": "boss", "conf": 0.9}, {"word": "is", "conf": 0.9}, {"word": "cross", "conf": 0.9}],
        WakeMode.CROSS_OR_HEY,
    )
    assert not ok  # mid-sentence chatter rejected!


def test_notch_geometry_and_theme_resolver():
    r = compute_notch_geometry(QRect(0, 0, 1920, 1080), 420, 88)
    assert r == QRect(750, 0, 420, 88)
    r2 = compute_notch_geometry(QRect(1920, 0, 1440, 900), 164, 30)
    assert r2 == QRect(1920 + 638, 0, 164, 30)
    assert resolve_is_dark("dark") is True
    assert resolve_is_dark("light") is False


def test_ocr_scoring_and_tight_phrase_box():
    lines = [
        OcrLine(
            "Home Downloads History",
            [
                ("Home", 10, 20, 60, 40),
                ("Downloads", 80, 20, 175, 40),
                ("History", 195, 20, 255, 40),
            ],
        ),
    ]
    hit = find_best_ocr_match("downloads", lines)
    assert hit is not None
    assert hit.text == "Downloads"
    assert hit.box_px == (80, 20, 95, 20)
    assert score_text_match("Sign in", "Sign in with Google") >= 0.80


def test_winrt_native_ocr_reads_real_segoe_ui_text():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (600, 140), "#FFFFFF")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 32)
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 45), "Open Downloads", fill="#111111", font=font)
    lines = recognize_screen_ocr(img)
    hit = find_best_ocr_match("Downloads", lines)
    assert hit is not None
    assert "downloads" in hit.text.lower()
    assert 20 <= hit.left <= 300


def test_box_2d_parser_handles_fenced_json_and_offsets():
    raw = '```json\n[{"box_2d": [450, 625, 575, 850], "label": "Subscribe"}]\n```'
    parsed = parse_box_2d_json(raw, 1920, 0, 1920, 1080)
    assert parsed == (1920 + 1200, 486, 1920 + 1632, 621, "Subscribe")
    assert parse_box_2d_json("[]", 0, 0, 1920, 1080) is None
    assert parse_box_2d_json("not json", 0, 0, 1920, 1080) is None


def test_set_of_mark_and_uia_matcher():
    from PIL import Image

    img = Image.new("RGB", (1280, 720), "#202020")
    els = [
        UiElement(1, "ButtonControl", "Cancel", 100, 100, 200, 140, 78, 111),
        UiElement(2, "ButtonControl", "Save changes", 400, 300, 560, 340, 250, 296),
    ]
    annotated = draw_set_of_mark(img, els, 0, 0, 1920, 1080)
    # Original image must remain unmutated, annotated copy must contain vermilion badge pixels
    assert img.getpixel((68, 68)) == (32, 32, 32)
    assert annotated.tobytes() != img.tobytes()
    assert find_best_uia_match("save", els) == els[1]


def test_drag_points_and_clipboard_and_stay_awake():
    from cross.config import CrossSettings

    pts = compute_drag_points((100, 200), (500, 600), steps=10)
    assert len(pts) == 11
    assert pts[0] == (100, 200)
    assert pts[5] == (300, 400)
    assert pts[-1] == (500, 600)

    # Stay-awake & FULL_AUTO permission default ON as requested
    s = CrossSettings()
    assert s.stay_awake is True
    assert s.permission_level == PermissionLevel.FULL_AUTO.value

    # Copy works cleanly under any permission tier
    ks = KillSwitchMonitor(on_abort=lambda _: None, on_hotkey=lambda: None)
    ex = DesktopExecutor(ks)
    prev = get_windows_clipboard()
    try:
        res = ex.execute("copy_to_clipboard", {"text": "Cross clipboard check ✓"}, PermissionLevel.CONFIRM_MEDIUM, [], (0, 0, 1920, 1080))
        assert res.ok
        assert get_windows_clipboard() == "Cross clipboard check ✓"
    finally:
        if prev is not None:
            set_windows_clipboard(prev)


def test_startup_command_and_memory_helper():
    from cross.startup import get_launch_command, get_process_memory_mb

    cmd = get_launch_command()
    assert "-m cross" in cmd
    assert "python" in cmd.lower()
    ws_mb, commit_mb = get_process_memory_mb()
    assert ws_mb > 1.0 and commit_mb > 1.0


def test_window_action_snap_math_and_close_risk():
    assert compute_snap_rect((0, 0, 1920, 1040), "left") == (0, 0, 960, 1040)
    assert compute_snap_rect((0, 0, 1920, 1040), "right") == (960, 0, 960, 1040)
    assert classify_risk("window_action", {"action": "maximize"}) is None
    assert classify_risk("window_action", {"action": "minimize", "window_title": "Chrome"}) is None
    assert classify_risk("window_action", {"action": "close", "window_title": "Notepad"}) == ("medium", "Close window: Notepad")


def test_alarm_parser_store_snooze_and_ring_audio(tmp_path):
    import datetime as dt

    from cross.scheduler import AlarmStore, make_alarm_ring_pcm_24k, parse_alarm_time

    ref = dt.datetime(2026, 12, 20, 1, 15, 0)
    # Relative
    t_rel = parse_alarm_time("in 20 minutes", now=ref)
    assert t_rel == (ref + dt.timedelta(minutes=20)).timestamp()
    # Future clock time today
    t_am = parse_alarm_time("7:30 am", now=ref)
    assert dt.datetime.fromtimestamp(t_am) == dt.datetime(2026, 12, 20, 7, 30, 0)
    # Past clock time rolls to tomorrow
    t_past = parse_alarm_time("1:00 am", now=ref)
    assert dt.datetime.fromtimestamp(t_past) == dt.datetime(2026, 12, 21, 1, 0, 0)
    assert parse_alarm_time("invalid time", now=ref) is None

    # Store persistence, due trigger, snooze, dismiss
    store = AlarmStore(tmp_path / "alarms.json")
    a = store.add_alarm(1000.0, "Gym")
    assert len(AlarmStore(tmp_path / "alarms.json").list_alarms()) == 1
    due = store.pop_due_alarms(now_epoch=1001.0)
    assert len(due) == 1 and due[0].id == a.id
    assert store.active_ringing() is not None
    snoozed = store.snooze_ringing(minutes=5)
    assert snoozed is not None and store.active_ringing() is None
    assert store.remove_alarm(snoozed.id) is True

    ring = make_alarm_ring_pcm_24k()
    assert len(ring) > 40000 and len(ring) % 2 == 0


def test_watcher_condition_and_timeout_pruning():
    from cross.scheduler import WatcherManager, WatcherTask, evaluate_watcher_condition

    task = WatcherTask(
        id="w1",
        target_to_click="Commit changes",
        wait_disappear="Uploading",
    )
    # Still uploading -> must NOT click!
    fire, saw = evaluate_watcher_condition(task, ["uploading 3 of 5 files", "commit changes"], True, True)
    assert not fire and saw
    # Upload text gone + Commit changes enabled -> FIRE!
    task.saw_disappear_text = saw
    fire2, _ = evaluate_watcher_condition(task, ["all files ready", "commit changes"], True, True)
    assert fire2
    # Button missing/disabled -> do NOT fire!
    fire3, _ = evaluate_watcher_condition(task, ["all files ready"], False, False)
    assert not fire3

    mgr = WatcherManager()
    w = mgr.add("Commit changes", wait_disappear="Uploading", timeout_s=30.0)
    assert len(mgr.prune_expired(now=w.created_epoch + 10.0)) == 0
    assert len(mgr.prune_expired(now=w.created_epoch + 35.0)) == 1
    assert mgr.list_tasks() == []
