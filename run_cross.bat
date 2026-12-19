@echo off
cd /d "%~dp0"
set OPENBLAS_NUM_THREADS=1
set OMP_NUM_THREADS=1
set MKL_NUM_THREADS=1

if not exist ".venv\Scripts\pythonw.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    ".venv\Scripts\pip.exe" install --upgrade pip
    ".venv\Scripts\pip.exe" install -r requirements.txt
)

if not exist "models\vosk-model-small-en-us-0.15" (
    echo Downloading offline Vosk wake-word model (~40 MB)...
    ".venv\Scripts\python.exe" setup_wake_model.py
)

start "" ".venv\Scripts\pythonw.exe" -m cross
