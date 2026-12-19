"""Downloads the offline Vosk small English wake-word model (~40 MB) into ./models/."""

from __future__ import annotations

import shutil
import urllib.request
import zipfile
from pathlib import Path

MODEL_NAME = "vosk-model-small-en-us-0.15"
MODEL_URL = f"https://alphacephei.com/vosk/models/{MODEL_NAME}.zip"
MODELS_DIR = Path(__file__).resolve().parent / "models"
TARGET_DIR = MODELS_DIR / MODEL_NAME


def main() -> None:
    if TARGET_DIR.exists():
        print(f"Model already exists at: {TARGET_DIR}")
        return

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = MODELS_DIR / f"{MODEL_NAME}.zip"
    print(f"Downloading {MODEL_URL} ...")
    urllib.request.urlretrieve(MODEL_URL, zip_path)

    print("Extracting...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(MODELS_DIR)

    zip_path.unlink(missing_ok=True)
    if not TARGET_DIR.exists():
        raise RuntimeError(f"Expected extracted folder not found: {TARGET_DIR}")
    print(f"Done! Offline wake-word model ready at: {TARGET_DIR}")


if __name__ == "__main__":
    main()
