from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .config import DEFAULT_CONFIG_DIR

ALARMS_FILE = DEFAULT_CONFIG_DIR / "alarms.json"


@dataclass
class AlarmEntry:
    id: str
    trigger_epoch: float
    label: str = "Wake up"
    enabled: bool = True
    ringing: bool = False

    def time_label(self) -> str:
        t = dt.datetime.fromtimestamp(self.trigger_epoch)
        return t.strftime("%I:%M %p").lstrip("0")


@dataclass
class WatcherTask:
    id: str
    target_to_click: str
    wait_appear: str = ""
    wait_disappear: str = ""
    window_title: str = ""
    timeout_s: float = 300.0
    created_epoch: float = 0.0
    saw_disappear_text: bool = False


def make_alarm_ring_pcm_24k(sample_rate: int = 24_000) -> bytes:
    """Warm, musical, gentle escalating wake-up chime (~1.4 s, zero external wav files)."""
    notes = [
        (392.00, 0.22, 0.16),  # G4
        (493.88, 0.22, 0.20),  # B4
        (587.33, 0.28, 0.24),  # D5
        (783.99, 0.44, 0.26),  # G5
    ]
    parts: list[np.ndarray] = []
    for freq, dur_s, amp in notes:
        t = np.linspace(0.0, dur_s, int(sample_rate * dur_s), endpoint=False, dtype=np.float32)
        env = np.minimum(1.0, t / 0.015) * np.exp(-t * 4.5)
        wave = (np.sin(2.0 * np.pi * freq * t) + 0.22 * np.sin(4.0 * np.pi * freq * t)) * env * amp
        parts.append(wave)
        parts.append(np.zeros(int(sample_rate * 0.05), dtype=np.float32))
    sig = np.concatenate(parts)
    return (sig * 32767.0).clip(-32768, 32767).astype(np.int16).tobytes()


def parse_alarm_time(spec: str, now: dt.datetime | None = None) -> float | None:
    """
    Parses flexible alarm specs into a future Unix timestamp:
    - '07:30', '7:30 am', '7:30pm', '19:45'
    - 'in 20 minutes', 'in 1 hour', 'in 45 seconds', '2h', '15m'
    """
    raw = spec.strip().lower()
    if not raw:
        return None
    ref = now or dt.datetime.now()

    # Relative: "in 20 min", "in 2 hours", "in 10 seconds", "15m", "2h"
    rel = re.match(r"^(?:in\s+)?(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)$", raw)
    if rel:
        val = int(rel.group(1))
        unit = rel.group(2)
        if val <= 0:
            return None
        if unit.startswith("s"):
            return (ref + dt.timedelta(seconds=val)).timestamp()
        if unit.startswith("m"):
            return (ref + dt.timedelta(minutes=val)).timestamp()
        return (ref + dt.timedelta(hours=val)).timestamp()

    # Clock time: "7 am", "7:30 pm", "19:05", "07:00"
    clk = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?$", raw)
    if clk:
        hour = int(clk.group(1))
        minute = int(clk.group(2) or "0")
        mer = clk.group(3)
        if minute > 59:
            return None
        if mer:
            if hour < 1 or hour > 12:
                return None
            if mer == "am":
                hour = 0 if hour == 12 else hour
            else:
                hour = 12 if hour == 12 else hour + 12
        elif hour > 23:
            return None
        target = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= ref:
            target += dt.timedelta(days=1)
        return target.timestamp()

    return None


def evaluate_watcher_condition(
    task: WatcherTask,
    visible_texts_lower: list[str],
    target_present: bool,
    target_enabled: bool,
) -> tuple[bool, bool]:
    """
    Pure helper deciding if a conditional watcher should fire right now.
    Returns (should_fire, updated_saw_disappear_text).
    """
    joined = "\n".join(visible_texts_lower)
    dis_key = task.wait_disappear.strip().lower()
    app_key = task.wait_appear.strip().lower()

    saw_dis = task.saw_disappear_text
    if dis_key:
        currently_visible = dis_key in joined
        if currently_visible:
            saw_dis = True
            return (False, saw_dis)
        # If disappearance text is NOT currently visible, proceed to check target/appear

    if app_key and app_key not in joined:
        return (False, saw_dis)

    # Require the target button/item to actually be visible and enabled
    if task.target_to_click.strip() and not (target_present and target_enabled):
        return (False, saw_dis)

    return (True, saw_dis)


class AlarmStore:
    """Thread-safe persistent JSON alarm manager."""

    def __init__(self, path: Path = ALARMS_FILE) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._alarms: list[AlarmEntry] = self._load()

    def _load(self) -> list[AlarmEntry]:
        try:
            if self._path.exists():
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                return [
                    AlarmEntry(
                        id=str(item["id"]),
                        trigger_epoch=float(item["trigger_epoch"]),
                        label=str(item.get("label", "Wake up")),
                        enabled=bool(item.get("enabled", True)),
                        ringing=False,
                    )
                    for item in raw
                    if isinstance(item, dict) and "id" in item and "trigger_epoch" in item
                ]
        except Exception:
            pass
        return []

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data = [
                {
                    "id": a.id,
                    "trigger_epoch": a.trigger_epoch,
                    "label": a.label,
                    "enabled": a.enabled,
                }
                for a in self._alarms
            ]
            self._path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def list_alarms(self) -> list[AlarmEntry]:
        with self._lock:
            return [AlarmEntry(**asdict(a)) for a in sorted(self._alarms, key=lambda x: x.trigger_epoch)]

    def add_alarm(self, trigger_epoch: float, label: str = "Wake up") -> AlarmEntry:
        entry = AlarmEntry(
            id=uuid.uuid4().hex[:8],
            trigger_epoch=trigger_epoch,
            label=label.strip() or "Wake up",
            enabled=True,
            ringing=False,
        )
        with self._lock:
            self._alarms.append(entry)
            self._save_locked()
        return entry

    def remove_alarm(self, alarm_id: str | None = None) -> bool:
        with self._lock:
            if not self._alarms:
                return False
            if not alarm_id:
                self._alarms.clear()
                self._save_locked()
                return True
            before = len(self._alarms)
            self._alarms = [a for a in self._alarms if a.id != alarm_id and a.label.lower() != alarm_id.lower()]
            if len(self._alarms) != before:
                self._save_locked()
                return True
            return False

    def dismiss_ringing(self) -> int:
        with self._lock:
            before = len(self._alarms)
            self._alarms = [a for a in self._alarms if not a.ringing]
            self._save_locked()
            return before - len(self._alarms)

    def snooze_ringing(self, minutes: int = 5) -> AlarmEntry | None:
        with self._lock:
            ringing = [a for a in self._alarms if a.ringing]
            if not ringing:
                return None
            first = ringing[0]
            self._alarms = [a for a in self._alarms if not a.ringing]
            snoozed = AlarmEntry(
                id=uuid.uuid4().hex[:8],
                trigger_epoch=time.time() + max(1, minutes) * 60.0,
                label=first.label,
                enabled=True,
                ringing=False,
            )
            self._alarms.append(snoozed)
            self._save_locked()
            return snoozed

    def pop_due_alarms(self, now_epoch: float | None = None) -> list[AlarmEntry]:
        now = time.time() if now_epoch is None else now_epoch
        due: list[AlarmEntry] = []
        with self._lock:
            for a in self._alarms:
                if a.enabled and not a.ringing and a.trigger_epoch <= now:
                    a.ringing = True
                    due.append(AlarmEntry(**asdict(a)))
        return due

    def active_ringing(self) -> AlarmEntry | None:
        with self._lock:
            r = next((a for a in self._alarms if a.ringing), None)
            return AlarmEntry(**asdict(r)) if r else None


class WatcherManager:
    """Lightweight 0-TPM background watcher manager (no separate Notch clutter)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: list[WatcherTask] = []

    def add(
        self,
        target_to_click: str,
        wait_appear: str = "",
        wait_disappear: str = "",
        window_title: str = "",
        timeout_s: float = 300.0,
    ) -> WatcherTask:
        t = WatcherTask(
            id=uuid.uuid4().hex[:8],
            target_to_click=target_to_click.strip(),
            wait_appear=wait_appear.strip(),
            wait_disappear=wait_disappear.strip(),
            window_title=window_title.strip(),
            timeout_s=max(15.0, min(1800.0, float(timeout_s))),
            created_epoch=time.time(),
        )
        with self._lock:
            self._tasks.append(t)
        return t

    def list_tasks(self) -> list[WatcherTask]:
        with self._lock:
            return list(self._tasks)

    def remove(self, task_id: str | None = None) -> int:
        with self._lock:
            if not task_id:
                n = len(self._tasks)
                self._tasks.clear()
                return n
            before = len(self._tasks)
            self._tasks = [t for t in self._tasks if t.id != task_id]
            return before - len(self._tasks)

    def prune_expired(self, now: float | None = None) -> list[WatcherTask]:
        ts = time.time() if now is None else now
        expired: list[WatcherTask] = []
        with self._lock:
            kept: list[WatcherTask] = []
            for t in self._tasks:
                if (ts - t.created_epoch) >= t.timeout_s:
                    expired.append(t)
                else:
                    kept.append(t)
            self._tasks = kept
        return expired

    def update_saw_disappear(self, task_id: str, value: bool) -> None:
        with self._lock:
            for t in self._tasks:
                if t.id == task_id:
                    t.saw_disappear_text = value
                    break
