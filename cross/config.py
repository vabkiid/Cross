from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path

import keyring

KEYRING_SERVICE = "CrossDesktopAssistant"
KEYRING_USER = "gemini_api_key"
DEFAULT_CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "Cross"
CONFIG_FILE = DEFAULT_CONFIG_DIR / "settings.json"
MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
VOSK_MODEL_DIR = MODELS_DIR / "vosk-model-small-en-us-0.15"

AVAILABLE_VOICES = ("Aoede", "Charon", "Kore", "Fenrir", "Puck")


class PermissionLevel(str, Enum):
    CONFIRM_MEDIUM = "confirm_medium"   # Ask before medium & high risk actions
    CONFIRM_HIGH = "confirm_high"       # Ask before high risk actions only
    FULL_AUTO = "full_auto"             # No confirmation prompts; executes user requests directly


class WakeMode(str, Enum):
    CROSS_OR_HEY = "cross_or_hey"   # Strict exact "Cross" / "Hey Cross"
    HEY_CROSS_ONLY = "hey_cross"    # Requires "Hey Cross" / "OK Cross"
    PTT_ONLY = "ptt_only"           # Hotkey Ctrl+Alt+Space only (lowest RAM)


@dataclass
class CrossSettings:
    permission_level: str = PermissionLevel.FULL_AUTO.value
    wake_mode: str = WakeMode.CROSS_OR_HEY.value
    model_name: str = "gemini-4-live"
    voice_name: str = "Aoede"
    user_name: str = ""
    theme: str = "system"
    input_device_index: int | None = None
    jpeg_width: int = 1280
    jpeg_quality: int = 75
    tpm_cap: int = 65_000
    follow_up_window_s: float = 10.0
    stay_awake: bool = True
    notch_enabled: bool = True
    chime_enabled: bool = True
    extra_privacy_terms: list[str] = field(default_factory=list)

    @classmethod
    def load(cls) -> "CrossSettings":
        try:
            if CONFIG_FILE.exists():
                raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                # Safely ignores deprecated keys (like old "mode") from earlier versions
                valid_fields = {f for f in cls.__dataclass_fields__}
                filtered = {k: v for k, v in raw.items() if k in valid_fields}
                return cls(**filtered)
        except Exception:
            pass
        return cls()

    def save(self) -> None:
        try:
            DEFAULT_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_FILE.write_text(
                json.dumps(asdict(self), indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


def get_api_key() -> str:
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        stored = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        return (stored or "").strip()
    except Exception:
        return ""


def set_api_key(key: str) -> bool:
    clean = key.strip()
    try:
        if not clean:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
        else:
            keyring.set_password(KEYRING_SERVICE, KEYRING_USER, clean)
        return True
    except Exception:
        return False
