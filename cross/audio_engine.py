from __future__ import annotations

import json
import queue
import re
import threading
import time
from collections import deque
from typing import Callable

import numpy as np

from .config import VOSK_MODEL_DIR, WakeMode

INPUT_RATE = 16_000
OUTPUT_RATE = 24_000
INPUT_BLOCK = 1600      # 100 ms @ 16 kHz mono int16
OUTPUT_BLOCK = 1200     # 50 ms @ 24 kHz mono int16 (smooth low-latency output)
PRE_ROLL_CHUNKS = 20    # 2.0 seconds of local PCM kept in RAM (0 Gemini TPM!)

# Strict grammar with confusable English decoys + [unk]:
# Decoy words absorb similar-sounding speech ("class", "close", "course", "hey guys", etc.)
# so Vosk stops forcing random room noise / speech onto "cross"!
WAKE_GRAMMAR_LIST = [
    "cross",
    "hey cross",
    "ok cross",
    "okay cross",
    # Confusable decoys (absorbed & rejected)
    "across",
    "class",
    "close",
    "clock",
    "crash",
    "crush",
    "grass",
    "glass",
    "plus",
    "boss",
    "loss",
    "toss",
    "cost",
    "lost",
    "cause",
    "because",
    "course",
    "of course",
    "chris",
    "crust",
    "trust",
    "press",
    "dress",
    "stress",
    "first",
    "worse",
    "hey guys",
    "hey there",
    "hey bro",
    "hey",
    "okay",
    "ok thanks",
    "hello",
    "hi",
    "yes",
    "yeah",
    "no",
    "stop",
    "what",
    "the",
    "[unk]",
]

MIN_CROSS_CONF = 0.82
MIN_PREFIX_CONF = 0.72
MIN_WAKE_RMS = 0.018


def parse_pcm_rate(mime_type: str | None, default: int = OUTPUT_RATE) -> int:
    """Extracts sample rate from Gemini inline_data mime_type (e.g. 'audio/pcm;rate=24000')."""
    if not mime_type:
        return default
    m = re.search(r"rate\s*=\s*(\d+)", mime_type, flags=re.IGNORECASE)
    if not m:
        return default
    rate = int(m.group(1))
    return rate if 8000 <= rate <= 48000 else default


def resample_int16_mono(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate or not pcm_bytes:
        return pcm_bytes
    usable = (len(pcm_bytes) // 2) * 2
    if usable <= 2:
        return pcm_bytes
    samples = np.frombuffer(pcm_bytes[:usable], dtype=np.int16).astype(np.float32)
    dst_len = max(1, int(round(samples.size * (dst_rate / float(src_rate)))))
    src_x = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
    dst_x = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    resampled = np.interp(dst_x, src_x, samples).clip(-32768, 32767).astype(np.int16)
    return resampled.tobytes()


def make_chime_pcm_24k() -> bytes:
    """Synthesizes a soft, pleasant 120 ms two-tone wake chime (zero external wav files)."""
    def tone(freq: float, dur_s: float, amp: float) -> np.ndarray:
        t = np.linspace(0.0, dur_s, int(OUTPUT_RATE * dur_s), endpoint=False, dtype=np.float32)
        env = np.minimum(1.0, t / 0.008) * np.exp(-t * 28.0)
        return np.sin(2.0 * np.pi * freq * t) * env * amp

    sig = np.concatenate([tone(523.25, 0.055, 0.14), tone(659.25, 0.085, 0.12)])
    return (sig * 32767.0).clip(-32768, 32767).astype(np.int16).tobytes()


def matches_wake_phrase(transcript: str, wake_mode: WakeMode) -> bool:
    """
    Strict exact-word matching for 'Cross' ONLY (zero fuzzy garbage like 'cras'/'kros'/'across').
    """
    text = transcript.strip().lower()
    if not text or text == "[unk]":
        return False
    if wake_mode == WakeMode.PTT_ONLY:
        return False
    if wake_mode == WakeMode.HEY_CROSS_ONLY:
        return bool(re.search(r"\b(hey|ok|okay)\s+cross\b", text))
    return bool(re.search(r"\bcross\b", text))


def matches_wake_words(
    words: list[dict],
    wake_mode: WakeMode,
    min_cross_conf: float = MIN_CROSS_CONF,
    min_prefix_conf: float = MIN_PREFIX_CONF,
) -> tuple[bool, float]:
    """
    Confidence-gated check against Vosk's `result` array (`[{word, conf, ...}]`).
    Returns (triggered, best_cross_confidence). Rejects noisy/uncertain guesses!
    """
    if not words or wake_mode == WakeMode.PTT_ONLY:
        return (False, 0.0)

    cleaned = [
        (str(w.get("word", "")).strip().lower(), float(w.get("conf", 0.0)))
        for w in words
    ]
    for i, (token, conf) in enumerate(cleaned):
        if token != "cross":
            continue
        if conf < min_cross_conf:
            return (False, conf)
        if wake_mode == WakeMode.HEY_CROSS_ONLY:
            if i > 0 and cleaned[i - 1][0] in ("hey", "ok", "okay") and cleaned[i - 1][1] >= min_prefix_conf:
                return (True, conf)
            return (False, conf)
        # CROSS_OR_HEY: reject if preceded immediately by random sentence chatter (> 2 words before)
        if i <= 2 and (i == 0 or cleaned[i - 1][0] in ("hey", "ok", "okay", "hi")):
            return (True, conf)
        if len(cleaned) == 1:
            return (True, conf)
        return (False, conf)
    return (False, 0.0)


class PcmPlaybackBuffer:
    """
    Continuous, strictly ordered byte ring buffer with jitter pre-buffer and click-free fades.
    Fixes the v0.1 FIFO leftover scrambling bug permanently.
    """

    def __init__(
        self,
        sample_rate: int = OUTPUT_RATE,
        prebuffer_ms: int = 160,
        max_buffer_s: float = 12.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.prebuffer_bytes = int(sample_rate * 2 * (prebuffer_ms / 1000.0))
        self.max_bytes = int(sample_rate * 2 * max_buffer_s)
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._priming = True
        self._flushed = False
        self._fade_samples = max(2, int(sample_rate * 0.010))  # 10 ms fade

    def write(self, pcm_bytes: bytes, source_rate: int = OUTPUT_RATE) -> None:
        if not pcm_bytes:
            return
        data = resample_int16_mono(pcm_bytes, source_rate, self.sample_rate)
        even = (len(data) // 2) * 2
        if even <= 0:
            return
        with self._lock:
            self._buf.extend(data[:even])
            self._flushed = False
            if len(self._buf) > self.max_bytes:
                overflow = ((len(self._buf) - self.max_bytes) // 2) * 2
                del self._buf[:overflow]

    def mark_turn_end(self) -> None:
        """Flushes any remaining short utterance (< prebuffer_ms) so short replies always play."""
        with self._lock:
            self._flushed = True

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()
            self._priming = True
            self._flushed = False

    def buffered_bytes(self) -> int:
        with self._lock:
            return len(self._buf)

    def is_playing(self) -> bool:
        with self._lock:
            return (not self._priming) and len(self._buf) > 0

    def read(self, needed_bytes: int) -> bytes:
        even_needed = (needed_bytes // 2) * 2
        with self._lock:
            if self._priming:
                if len(self._buf) >= self.prebuffer_bytes or (self._flushed and len(self._buf) > 0):
                    self._priming = False
                else:
                    return b"\x00" * even_needed

            avail = len(self._buf)
            if avail == 0:
                self._priming = True
                return b"\x00" * even_needed

            if avail >= even_needed:
                out = bytes(self._buf[:even_needed])
                del self._buf[:even_needed]
                return out

            # Partial tail on underrun: apply gentle 10 ms fade-out to avoid click/pop
            tail_raw = bytes(self._buf)
            self._buf.clear()
            self._priming = True
            self._flushed = False
            arr = np.frombuffer(tail_raw, dtype=np.int16).astype(np.float32)
            fade_n = min(arr.size, self._fade_samples)
            if fade_n > 1:
                arr[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
            padded = np.zeros(even_needed // 2, dtype=np.int16)
            padded[: arr.size] = arr.clip(-32768, 32767).astype(np.int16)
            return padded.tobytes()


def list_input_devices() -> list[tuple[int, str]]:
    """Lists usable Windows microphone input devices for the Settings picker."""
    result: list[tuple[int, str]] = []
    try:
        import sounddevice as sd

        seen_names: set[str] = set()
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                name = str(dev.get("name", f"Mic {idx}")).strip()
                # Skip duplicate MME/DirectSound aliases with identical names
                if name in seen_names:
                    continue
                seen_names.add(name)
                result.append((idx, name))
    except Exception:
        pass
    return result


class AudioEngine:
    """
    Always-on 0-TPM local mic + ordered 24 kHz playback engine:
    - SLEEPING: audio stays strictly local (offline Vosk + 2.0 s circular pre-roll). 0 Gemini TPM!
    - AWAKE: flushes pre-roll right into Gemini Live, then streams RMS-VAD-gated speech.
    - FOLLOW-UP: stays awake for `follow_up_window_s` after Cross finishes speaking.
    """

    def __init__(
        self,
        on_wake: Callable[[str, list[bytes]], None],
        on_mic_chunk: Callable[[bytes], None],
        on_audio_end: Callable[[], None],
        on_mic_level: Callable[[float], None],
        on_out_level: Callable[[float], None],
        on_wake_heard: Callable[[str], None],
        on_status: Callable[[str], None],
    ) -> None:
        self._on_wake = on_wake
        self._on_mic_chunk = on_mic_chunk
        self._on_audio_end = on_audio_end
        self._on_mic_level = on_mic_level
        self._on_out_level = on_out_level
        self._on_wake_heard = on_wake_heard
        self._on_status = on_status

        self.wake_mode: WakeMode = WakeMode.CROSS_OR_HEY
        self.input_device_index: int | None = None
        self.follow_up_window_s: float = 10.0
        self.stay_awake: bool = True
        self.chime_enabled: bool = True

        self._awake = threading.Event()
        self._ptt_active = threading.Event()
        self._running = threading.Event()
        self._waiting_for_reply = threading.Event()
        self._utterance_open = False
        self._last_voice_ts = 0.0
        self._last_reply_done_ts = 0.0
        self._last_wake_ts = 0.0
        self._last_chime_ts = 0.0

        self._playback = PcmPlaybackBuffer(sample_rate=OUTPUT_RATE, prebuffer_ms=160)
        self._chime_pcm = make_chime_pcm_24k()
        self._pre_roll: deque[bytes] = deque(maxlen=PRE_ROLL_CHUNKS)

        self._in_stream = None
        self._out_stream = None
        self._proc_queue: queue.Queue[bytes] = queue.Queue(maxsize=80)
        self._worker: threading.Thread | None = None
        self._vosk_rec = None
        self._vosk_loaded = False
        self._vosk_lock = threading.Lock()
        self._utterance_peak_rms = 0.0

    def set_awake(self, awake: bool) -> None:
        if awake:
            self._awake.set()
            self._last_voice_ts = time.monotonic()
            self._last_reply_done_ts = time.monotonic()
        else:
            self._awake.clear()
            self._waiting_for_reply.clear()

    def set_ptt(self, active: bool) -> None:
        if active:
            self._ptt_active.set()
            self._awake.set()
            self._last_voice_ts = time.monotonic()
        else:
            self._ptt_active.clear()

    def is_awake(self) -> bool:
        return self._awake.is_set()

    def is_speaking(self) -> bool:
        return self._playback.is_playing()

    def play_pcm(self, pcm_bytes: bytes, sample_rate: int = OUTPUT_RATE) -> None:
        self._playback.write(pcm_bytes, source_rate=sample_rate)

    def mark_reply_complete(self) -> None:
        self._playback.mark_turn_end()
        self._waiting_for_reply.clear()
        self._last_reply_done_ts = time.monotonic()

    def play_wake_chime(self) -> None:
        if self.chime_enabled:
            self._last_chime_ts = time.monotonic()
            self._playback.write(self._chime_pcm, source_rate=OUTPUT_RATE)
            self._playback.mark_turn_end()

    def clear_playback(self) -> None:
        self._playback.clear()
        self._waiting_for_reply.clear()

    def set_input_device(self, device_index: int | None) -> None:
        self.input_device_index = device_index
        if self._running.is_set():
            self._restart_input_stream()

    def _restart_input_stream(self) -> None:
        if self._in_stream is not None:
            try:
                self._in_stream.stop()
                self._in_stream.close()
            except Exception:
                pass
            self._in_stream = None
        try:
            import sounddevice as sd

            def in_cb(indata, frames, time_info, status):
                try:
                    self._proc_queue.put_nowait(bytes(indata))
                except queue.Full:
                    pass

            self._in_stream = sd.RawInputStream(
                device=self.input_device_index,
                samplerate=INPUT_RATE,
                blocksize=INPUT_BLOCK,
                dtype="int16",
                channels=1,
                callback=in_cb,
            )
            self._in_stream.start()
        except Exception as exc:
            self._on_status(f"Mic error: {exc}")

    def set_wake_mode(self, wake_mode: WakeMode) -> None:
        self.wake_mode = wake_mode
        if wake_mode == WakeMode.PTT_ONLY:
            self._unload_vosk()
        elif self._running.is_set() and not self._vosk_loaded:
            threading.Thread(target=self._load_vosk_if_available, daemon=True).start()

    def _unload_vosk(self) -> None:
        """Frees ~125 MB of Vosk model RAM when wake-word is switched to hotkey-only."""
        with self._vosk_lock:
            if self._vosk_rec is not None or self._vosk_loaded:
                self._vosk_rec = None
                self._vosk_loaded = False
                from .startup import trim_working_set

                trim_working_set()

    def _load_vosk_if_available(self) -> None:
        if self.wake_mode == WakeMode.PTT_ONLY:
            return
        with self._vosk_lock:
            if self._vosk_loaded:
                return
            self._vosk_loaded = True
            if not VOSK_MODEL_DIR.exists():
                self._on_status("Wake model missing — Ctrl+Alt+Space backup")
                return
            try:
                from vosk import KaldiRecognizer, Model, SetLogLevel

                SetLogLevel(-1)
                model = Model(str(VOSK_MODEL_DIR))
                rec = KaldiRecognizer(model, INPUT_RATE, json.dumps(WAKE_GRAMMAR_LIST))
                rec.SetWords(True)  # Enables per-word confidence scores for strict wake gating!
                self._vosk_rec = rec
                self._on_status('Listening strictly for "Cross" (0 TPM)')
            except Exception as exc:
                self._vosk_rec = None
                self._on_status(f"Wake unavailable: {exc}")

    def start(self) -> None:
        if self._running.is_set():
            return
        self._running.set()
        self._worker = threading.Thread(target=self._run_loop, daemon=True)
        self._worker.start()

        self._restart_input_stream()
        try:
            import sounddevice as sd

            def out_cb(outdata, frames, time_info, status):
                needed = frames * 2  # int16 mono
                chunk = self._playback.read(needed)
                outdata[:] = chunk
                arr = np.frombuffer(chunk, dtype=np.int16)
                if arr.size:
                    lvl = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2))) / 32768.0
                    self._on_out_level(min(1.0, lvl * 6.0))

            self._out_stream = sd.RawOutputStream(
                samplerate=OUTPUT_RATE,
                blocksize=OUTPUT_BLOCK,
                dtype="int16",
                channels=1,
                callback=out_cb,
            )
            self._out_stream.start()
        except Exception as exc:
            self._on_status(f"Speaker error: {exc}")

    def _run_loop(self) -> None:
        if self.wake_mode != WakeMode.PTT_ONLY:
            self._load_vosk_if_available()
        while self._running.is_set():
            try:
                data = self._proc_queue.get(timeout=0.25)
            except queue.Empty:
                continue

            # Always keep local 2.0s pre-roll (0 Gemini TPM)
            self._pre_roll.append(data)

            samples = np.frombuffer(data, dtype=np.int16)
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) / 32768.0 if samples.size else 0.0
            self._on_mic_level(min(1.0, rms * 8.0))

            now = time.monotonic()
            if self._awake.is_set():
                # Suppress echo while Cross speaks, but NEVER swallow speech right after the short wake chime
                in_chime = (now - self._last_chime_ts) < 0.25
                speaking = self._playback.is_playing() and not in_chime
                if self._ptt_active.is_set() or (rms >= 0.011 and not speaking):
                    self._last_voice_ts = now
                    self._utterance_open = True
                    self._on_mic_chunk(data)
                elif self._utterance_open and not speaking and (now - self._last_voice_ts) <= 0.65:
                    # Brief trailing silence so Gemini captures final consonant cleanly
                    self._on_mic_chunk(data)
                elif self._utterance_open and not speaking:
                    # CRITICAL: Flush Gemini server-side VAD immediately -> replies start in < 1s!
                    self._utterance_open = False
                    self._waiting_for_reply.set()
                    self._on_audio_end()
                elif (
                    not self.stay_awake
                    and not speaking
                    and not self._waiting_for_reply.is_set()
                    and (now - max(self._last_voice_ts, self._last_reply_done_ts)) > self.follow_up_window_s
                ):
                    self._awake.clear()
                    if self._vosk_rec is not None:
                        self._vosk_rec.Reset()
                    self._on_status('Listening locally for "Cross" (0 TPM)')
            else:
                rec = self._vosk_rec
                if rec is not None and self.wake_mode != WakeMode.PTT_ONLY:
                    if rms > self._utterance_peak_rms:
                        self._utterance_peak_rms = rms
                    # ONLY evaluate finalized AcceptWaveform() results (zero hair-trigger PartialResult wakes!)
                    if rec.AcceptWaveform(data):
                        res = json.loads(rec.Result() or "{}")
                        text = res.get("text", "").strip()
                        words = res.get("result") or []
                        peak_rms = self._utterance_peak_rms
                        self._utterance_peak_rms = 0.0
                        if not text or text == "[unk]":
                            continue
                        ok_wake, cross_conf = matches_wake_words(words, self.wake_mode)
                        if peak_rms < MIN_WAKE_RMS:
                            self._on_wake_heard(f'{text} (too quiet, ignored)')
                        elif ok_wake and (now - self._last_wake_ts > 2.2):
                            self._on_wake_heard(f'WAKE: "{text}" (conf {cross_conf:.2f})')
                            self._trigger_wake(text, now)
                        else:
                            tag = f"conf {cross_conf:.2f}" if cross_conf > 0 else "ignored"
                            self._on_wake_heard(f'{text} ({tag})')

    def _trigger_wake(self, text: str, now: float) -> None:
        self._last_wake_ts = now
        self._awake.set()
        self._last_voice_ts = now
        self._last_reply_done_ts = now
        # Snapshot up to 2.0s of speech preceding wake detection so "Cross, open Chrome" stays intact
        pre_roll = list(self._pre_roll)
        self._pre_roll.clear()
        self.play_wake_chime()
        self._on_wake(text, pre_roll)

    def stop(self) -> None:
        self._running.clear()
        for stream in (self._in_stream, self._out_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
        self._in_stream = None
        self._out_stream = None
